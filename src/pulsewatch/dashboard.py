"""The Pulsewatch dashboard: `pulsewatch-dashboard` (DECISIONS.md, D-006).

A small FastAPI service in the monitoring namespace (and in compose). It serves the
frontend (frontend/, built by Vite into pulsewatch/web/) and the JSON the page polls:
GET /api/status (from Prometheus), GET /api/targets/{name} (the details panel, from
Prometheus) and GET /api/alerts (the alert inbox, from Alertmanager and the alert sink).

The colours come from Prometheus, not from one agent: each agent only knows its own
region, and Prometheus scrapes all of them. A target is

  * "up" (green)       when every region sees it up and none is slow,
  * "degraded" (yellow) when some regions see it down but not all (the condition of
    TargetDownInSomeRegions), or TargetSlow fires for it in some region,
  * "down" (red)       when every region sees it down (the condition of TargetDown).

These are the alert conditions as they stand now, without the alerts' `for:` delays, so
the page turns red as soon as every region agrees and before TargetDown pages (2m later).
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlencode

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_serializer

from pulsewatch import __version__
from pulsewatch.alertcards import heartbeat_line, notification_cards

log = logging.getLogger("pulsewatch.dashboard")

DEFAULT_PROMETHEUS_URL = "http://prometheus:9090"
DEFAULT_PORT = 8090
# How far back GET /api/status looks for the moment a region's state last changed, and
# the resolution of that answer ("since 14:02" is right to the minute).
LOOKBACK = timedelta(hours=24)
HISTORY_STEP = timedelta(minutes=1)
QUERY_TIMEOUT = 5.0

# The queries. Every one is grouped by (target, region): the same labels the alerts use.
Q_UP = "pulsewatch_up"
# Mean round-trip time over the last 5 minutes, from the histogram's sum and count.
Q_LATENCY = (
    "sum by (target, region) (rate(pulsewatch_probe_latency_seconds_sum[5m]))"
    " / sum by (target, region) (rate(pulsewatch_probe_latency_seconds_count[5m]))"
)
Q_SLOW = 'ALERTS{alertname="TargetSlow", alertstate="firing"}'
# The p95 the TargetSlow alert compares with 2 s (a recording rule in rules.yml).
Q_P95 = "pulsewatch:latency_p95_seconds"
# The live chart on each tile: mean round-trip time per 2-minute window (wide enough to
# hold a probe of a 60 s target), sampled every SERIES_STEP for the last SERIES_POINTS
# points (10 minutes).
Q_LATENCY_SERIES = (
    "sum by (target, region) (rate(pulsewatch_probe_latency_seconds_sum[2m]))"
    " / sum by (target, region) (rate(pulsewatch_probe_latency_seconds_count[2m]))"
)
SERIES_STEP = timedelta(seconds=15)
SERIES_POINTS = 40
# Always firing on purpose (the heartbeat of the alerting path): not something to show.
HIDDEN_ALERTS = frozenset({"Watchdog"})
DEFAULT_GRAFANA_URL = "http://localhost:3000"
# The agent API for the "probe results" link in the details panel: an address for the
# viewer's browser (compose and `make k8s-forward` both publish one agent's API on :8000).
DEFAULT_API_URL = "http://localhost:8000"
GRAFANA_DASHBOARD_UID = "pulsewatch-overview"  # deploy/grafana/dashboards/pulsewatch.json

# The details panel (D-006 step 2): the ranges a viewer can pick. 7 days fits inside
# Prometheus' 8-day retention.
Range = Literal["1h", "24h", "7d"]
RANGES: dict[str, timedelta] = {
    "1h": timedelta(hours=1),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
}
# Per (target, region) over the range; {sel} is the target's label matcher, {r} the range.
Q_RANGE_UPTIME = "avg_over_time(pulsewatch_up{sel}[{r}])"
Q_RANGE_LATENCY = (
    "sum by (target, region) (rate(pulsewatch_probe_latency_seconds_sum{sel}[{r}]))"
    " / sum by (target, region) (rate(pulsewatch_probe_latency_seconds_count{sel}[{r}]))"
)
Q_RANGE_P95 = (
    "histogram_quantile(0.95, sum by (le, target, region)"
    " (rate(pulsewatch_probe_latency_seconds_bucket{sel}[{r}])))"
)
Q_RANGE_CHECKS = "sum by (target, region) (increase(pulsewatch_probes_total{sel}[{r}]))"
Q_RANGE_FAILED = "sum by (target, region) (increase(pulsewatch_probes_total{sel_down}[{r}]))"
Q_LAST_ERROR = "pulsewatch_last_error_timestamp_seconds{sel}"

# The alert inbox (D-006 step 3). Service addresses the dashboard itself connects to:
DEFAULT_ALERTMANAGER_URL = "http://alertmanager:9093"
DEFAULT_ALERTSINK_URL = "http://alert-sink:9095"
# ...and the sink's own page, as an address for the viewer's browser (compose and
# `make k8s-forward` both publish it on :9095).
DEFAULT_INBOX_URL = "http://localhost:9095"
# The inbox shows the newest notifications; the sink keeps up to 500.
INBOX_LIMIT = 50

# The built frontend, shipped inside the package (the image's frontend build stage puts it
# there; locally, `npm run build` in frontend/ does).
WEB_DIR = Path(str(files("pulsewatch").joinpath("web")))
_FAVICON = files("pulsewatch").joinpath("static/favicon.svg").read_bytes()

# Everything the page loads comes from this service: no CDN, no inline script.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; font-src 'self'; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

NOT_BUILT_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Pulsewatch</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml"></head>
<body><h1>Pulsewatch</h1>
<p>The dashboard frontend is not built. Run <code>npm ci &amp;&amp; npm run build</code>
in <code>frontend/</code>, or use the Docker image, which builds it.</p>
<p>The data is already here: <a href="/api/status">/api/status</a>.</p></body></html>
"""

State = Literal["up", "degraded", "down"]


class PrometheusError(Exception):
    """Prometheus could not be reached or answered with an error."""


class UpstreamError(Exception):
    """Alertmanager or the alert sink could not be read."""


# --- Response models ----------------------------------------------------------------------


def _iso(v: datetime | None) -> str | None:
    return None if v is None else v.isoformat()


class RegionStatus(BaseModel):
    """What one region sees of one target, right now."""

    region: str = Field(examples=["eu-sim"])
    up: bool = Field(description="The region's last probe succeeded.")
    since: datetime | None = Field(
        description="When this region's up/down state began (to the minute); null if it "
        "has not changed within lookback_hours.",
        json_schema_extra={"format": "date-time"},
    )
    latency_ms: float | None = Field(
        description="Mean round-trip time over the last 5 minutes; null without responses.",
        examples=[120.4],
    )
    slow: bool = Field(description="TargetSlow is firing for this region (p95 above 2s).")
    p95_ms: float | None = Field(
        default=None,
        description="95th percentile latency over the last 5 minutes (what TargetSlow uses).",
        examples=[410.0],
    )
    latency_series: list[float | None] = Field(
        default_factory=list,
        description="The live chart: mean latency in ms per point, oldest first, starting at "
        "series_start every series_step_seconds; null where there was no response.",
    )

    @field_serializer("since")
    def _since(self, v: datetime | None) -> str | None:
        return _iso(v)


class ActiveAlert(BaseModel):
    """An alert Prometheus is firing now (Watchdog, the heartbeat, is left out)."""

    name: str = Field(examples=["TargetDown"])
    severity: str = Field(examples=["page"])
    summary: str = Field(examples=["example is down from every region"])
    target: str | None = Field(default=None, examples=["example"])
    region: str | None = Field(default=None, examples=["us-sim"])
    since: datetime | None = Field(
        default=None,
        description="When the alert's condition became true (its pending start).",
        json_schema_extra={"format": "date-time"},
    )

    @field_serializer("since")
    def _since(self, v: datetime | None) -> str | None:
        return _iso(v)


class TargetStatus(BaseModel):
    """One card on the dashboard."""

    name: str = Field(examples=["example"])
    state: State = Field(
        description="up: up everywhere; degraded: down in some regions, or slow; "
        "down: down in every region."
    )
    since: datetime | None = Field(
        description="up/down: when the target entered this state (the last region to "
        "change); degraded: when the first region still down went down. Null if unknown "
        "or older than lookback_hours.",
        json_schema_extra={"format": "date-time"},
    )
    latency_ms: float | None = Field(
        description="Mean of the regions' latency_ms; null without responses.", examples=[120.4]
    )
    uptime_percent: float | None = Field(
        default=None,
        description="Share of minutes up over lookback_hours, across the regions, to 3 "
        "decimals; null without history.",
        examples=[99.861],
    )
    regions: list[RegionStatus]

    @field_serializer("since")
    def _since(self, v: datetime | None) -> str | None:
        return _iso(v)


class DashboardStatus(BaseModel):
    generated_at: datetime = Field(json_schema_extra={"format": "date-time"})
    lookback_hours: int = Field(description="How far back `since` is looked up.", examples=[24])
    regions: list[str] = Field(default_factory=list, description="Every region reporting now.")
    series_start: datetime | None = Field(
        default=None,
        description="Time of the first point of every latency_series.",
        json_schema_extra={"format": "date-time"},
    )
    series_step_seconds: int = Field(default=int(SERIES_STEP.total_seconds()))
    targets: list[TargetStatus] = Field(
        description="Worst first (down, degraded, up), then by name. Empty when no probe "
        "agent reports (ProbeAgentsAbsent)."
    )
    alerts: list[ActiveAlert] = Field(
        default_factory=list, description="Firing alerts, pages first, then oldest first."
    )
    grafana_url: str | None = Field(default=None, examples=[DEFAULT_GRAFANA_URL])

    @field_serializer("generated_at")
    def _generated(self, v: datetime) -> str:
        return v.isoformat()

    @field_serializer("series_start")
    def _series_start(self, v: datetime | None) -> str | None:
        return _iso(v)


class LastError(BaseModel):
    message: str = Field(examples=["ConnectError: Connection refused"])
    at: datetime = Field(json_schema_extra={"format": "date-time"})

    @field_serializer("at")
    def _at(self, v: datetime) -> str:
        return v.isoformat()


class RegionDetails(BaseModel):
    """One region's view of one target over the selected range."""

    region: str = Field(examples=["eu-sim"])
    uptime_percent: float | None = Field(
        description="Share of scrapes that saw the target up, to 3 decimals.", examples=[99.861]
    )
    latency_ms: float | None = Field(description="Mean round-trip time.", examples=[120.4])
    p95_ms: float | None = Field(description="95th percentile latency.", examples=[410.0])
    checks: int | None = Field(description="Probes run (Prometheus' estimate).", examples=[1440])
    failed: int | None = Field(description="Probes that failed.", examples=[2])
    last_error: LastError | None = Field(
        description="The last failed probe this agent has seen since it started; null if none."
    )


class TargetDetails(BaseModel):
    """The details panel of one target (D-006 step 2)."""

    name: str = Field(examples=["example"])
    range: Range
    range_seconds: int = Field(examples=[86400])
    generated_at: datetime = Field(json_schema_extra={"format": "date-time"})
    regions: list[RegionDetails]
    grafana_url: str | None = Field(
        description="Grafana's overview dashboard for this target and range; null when "
        "the dashboard has no Grafana link."
    )
    api_url: str | None = Field(
        description="This target's recent probe results in the agent API (one region)."
    )

    @field_serializer("generated_at")
    def _generated(self, v: datetime) -> str:
        return v.isoformat()


class InboxCard(BaseModel):
    """One alert of one notification the sink received (pulsewatch.alertcards.Card)."""

    key: str
    status: Literal["firing", "resolved"]
    tone: Literal["down", "degraded", "up", "neutral"] = Field(
        description="The card's colour: page = down, warn = degraded, resolved = up."
    )
    tag: str = Field(examples=["Page"])
    name: str = Field(examples=["TargetDown"])
    summary: str = Field(examples=["example is down from every region"])
    target: str | None = None
    region: str | None = None
    receiver: str = Field(description="Alertmanager receiver it was delivered to.")
    received_at: str = Field(json_schema_extra={"format": "date-time"})
    starts_at: str | None = Field(default=None, json_schema_extra={"format": "date-time"})
    ends_at: str | None = Field(default=None, json_schema_extra={"format": "date-time"})


class HeartbeatStatus(BaseModel):
    """The alert sink's dead man's switch, as one sentence."""

    state: Literal["ok", "waiting", "missing"]
    tone: Literal["up", "neutral", "down"]
    text: str = Field(examples=["Alerting path OK: last heartbeat 12s ago."])
    last_seen: str | None = None


class HeldBack(BaseModel):
    """An alert Prometheus fires but Alertmanager does not send (inhibited or silenced)."""

    name: str = Field(examples=["TargetSlow"])
    severity: str = Field(examples=["warn"])
    summary: str
    target: str | None = None
    region: str | None = None
    by: list[str] = Field(
        default_factory=list, description="The alerts that inhibit it.", examples=[["TargetDown"]]
    )
    reason: str = Field(examples=["Not sent: TargetDown is firing for the same target."])


class AlertInbox(BaseModel):
    """GET /api/alerts: what reached the alert sink, and what Alertmanager holds back."""

    generated_at: datetime = Field(json_schema_extra={"format": "date-time"})
    heartbeat: HeartbeatStatus | None = Field(description="Null when the sink can't be read.")
    notifications: list[InboxCard] = Field(
        description=f"Newest first, at most {INBOX_LIMIT}; one card per alert."
    )
    total: int = Field(description="Cards in the sink's inbox (it keeps 500 notifications).")
    held_back: list[HeldBack]
    inbox_url: str | None = Field(
        default=None, description="The sink's own page, for the viewer's browser."
    )
    alertmanager_error: str | None = Field(
        default=None, description="Why Alertmanager couldn't be read; null when it could."
    )
    alert_sink_error: str | None = Field(
        default=None, description="Why the alert sink couldn't be read; null when it could."
    )

    @field_serializer("generated_at")
    def _generated(self, v: datetime) -> str:
        return v.isoformat()


# --- The status rules (pure functions) ----------------------------------------------------

Key = tuple[str, str]  # (target, region)


@dataclass(frozen=True)
class Snapshot:
    """What Prometheus said, grouped by (target, region)."""

    up: dict[Key, bool]
    latency_s: dict[Key, float]
    slow: set[Key]
    history: dict[Key, list[tuple[float, bool]]]  # (unix time, up), oldest first
    p95_s: dict[Key, float] = field(default_factory=dict)
    series: dict[Key, dict[int, float | None]] = field(default_factory=dict)  # unix s -> s
    alerts: list[ActiveAlert] = field(default_factory=list)


def series_grid(now: datetime) -> list[int]:
    """The SERIES_POINTS timestamps of the live chart, aligned to SERIES_STEP."""
    step = int(SERIES_STEP.total_seconds())
    end = int(now.timestamp()) // step * step
    return [end - step * i for i in range(SERIES_POINTS - 1, -1, -1)]


def uptime_percent(points: Iterable[tuple[float, bool]]) -> float | None:
    values = [up for _, up in points]
    return round(100 * sum(values) / len(values), 3) if values else None


def _ms(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds * 1000, 1)


_ALERT_ORDER = {"page": 0, "warn": 1}


def sort_alerts(alerts: list[ActiveAlert]) -> list[ActiveAlert]:
    oldest = datetime.max.replace(tzinfo=UTC)
    return sorted(
        alerts,
        key=lambda a: (_ALERT_ORDER.get(a.severity, 2), a.since or oldest, a.name, a.target or ""),
    )


def run_start(
    points: list[tuple[float, bool]], current: bool, window_start: float, step: float
) -> datetime | None:
    """When the trailing run of `current` values in `points` began.

    None when that run reaches back to the start of the window (the state is older than
    the lookback) or there is no point with the current value at the end.
    """
    start: float | None = None
    for ts, value in reversed(points):
        if value != current:
            break
        start = ts
    if start is None or start <= window_start + step:
        return None
    return datetime.fromtimestamp(start, UTC)


def classify(regions: list[RegionStatus]) -> State:
    """The colour rule, the same conditions as TargetDown / TargetDownInSomeRegions / TargetSlow."""
    if not any(r.up for r in regions):
        return "down"
    if not all(r.up for r in regions) or any(r.slow for r in regions):
        return "degraded"
    return "up"


def _latest(values: Iterable[datetime | None]) -> datetime | None:
    known = [v for v in values if v is not None]
    return max(known) if known else None


def target_since(state: State, regions: list[RegionStatus]) -> datetime | None:
    if state == "degraded":
        down = [r.since for r in regions if not r.up]
        if not down:
            return None  # only slow: TargetSlow's own start time is not tracked here
        # Earliest of the regions still down; unknown (older than the lookback) wins.
        return None if None in down else min(d for d in down if d is not None)
    # up / down: in this state since the last region joined it.
    return _latest(r.since for r in regions)


_SEVERITY = {"down": 0, "degraded": 1, "up": 2}


def build_status(
    snap: Snapshot,
    now: datetime,
    lookback: timedelta = LOOKBACK,
    step: timedelta = HISTORY_STEP,
    grafana_url: str | None = None,
) -> DashboardStatus:
    window_start = (now - lookback).timestamp()
    grid = series_grid(now)
    by_target: dict[str, list[RegionStatus]] = {}
    for key, up in sorted(snap.up.items()):
        target, region = key
        points = snap.series.get(key, {})
        by_target.setdefault(target, []).append(
            RegionStatus(
                region=region,
                up=up,
                since=run_start(snap.history.get(key, []), up, window_start, step.total_seconds()),
                latency_ms=_ms(snap.latency_s.get(key)),
                slow=key in snap.slow,
                p95_ms=_ms(snap.p95_s.get(key)),
                latency_series=[_ms(points.get(ts)) for ts in grid],
            )
        )
    targets = []
    for name, regions in by_target.items():
        state = classify(regions)
        latencies = [r.latency_ms for r in regions if r.latency_ms is not None]
        history = [p for r in regions for p in snap.history.get((name, r.region), [])]
        targets.append(
            TargetStatus(
                name=name,
                state=state,
                since=target_since(state, regions),
                latency_ms=round(sum(latencies) / len(latencies), 1) if latencies else None,
                uptime_percent=uptime_percent(history),
                regions=regions,
            )
        )
    targets.sort(key=lambda t: (_SEVERITY[t.state], t.name))
    return DashboardStatus(
        generated_at=now,
        lookback_hours=int(lookback.total_seconds() // 3600),
        regions=sorted({region for _, region in snap.up}),
        series_start=datetime.fromtimestamp(grid[0], UTC),
        targets=targets,
        alerts=sort_alerts(snap.alerts),
        grafana_url=grafana_url,
    )


def label_matcher(**labels: str) -> str:
    """A PromQL label selector with every value escaped: {target="a\\"b"}."""
    parts = []
    for k, v in labels.items():
        escaped = v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        parts.append(f'{k}="{escaped}"')
    return "{" + ", ".join(parts) + "}"


def range_query(template: str, name: str, range_: str) -> str:
    return (
        template.replace("{sel_down}", label_matcher(target=name, result="down"))
        .replace("{sel}", label_matcher(target=name))
        .replace("{r}", range_)
    )


def grafana_link(base: str | None, name: str, range_: str) -> str | None:
    if not base:
        return None
    query = urlencode({"var-target": name, "from": f"now-{range_}", "to": "now"})
    return f"{base.rstrip('/')}/d/{GRAFANA_DASHBOARD_UID}/?{query}"


def api_link(base: str | None, name: str) -> str | None:
    return f"{base.rstrip('/')}/targets/{quote(name, safe='')}/results" if base else None


def _count(v: float | None) -> int | None:
    return None if v is None else round(v)


@dataclass(frozen=True)
class RangeSnapshot:
    """What Prometheus said about one target over one range, by region."""

    regions: list[str]
    uptime: dict[str, float | None] = field(default_factory=dict)
    latency_s: dict[str, float | None] = field(default_factory=dict)
    p95_s: dict[str, float | None] = field(default_factory=dict)
    checks: dict[str, float | None] = field(default_factory=dict)
    failed: dict[str, float | None] = field(default_factory=dict)
    last_error: dict[str, LastError] = field(default_factory=dict)


def build_details(
    name: str,
    range_: Range,
    snap: RangeSnapshot,
    now: datetime,
    grafana_url: str | None = None,
    api_url: str | None = None,
) -> TargetDetails:
    regions = []
    for region in snap.regions:
        uptime = snap.uptime.get(region)
        regions.append(
            RegionDetails(
                region=region,
                uptime_percent=None if uptime is None else round(100 * uptime, 3),
                latency_ms=_ms(snap.latency_s.get(region)),
                p95_ms=_ms(snap.p95_s.get(region)),
                checks=_count(snap.checks.get(region)),
                failed=_count(snap.failed.get(region)),
                last_error=snap.last_error.get(region),
            )
        )
    return TargetDetails(
        name=name,
        range=range_,
        range_seconds=int(RANGES[range_].total_seconds()),
        generated_at=now,
        regions=regions,
        grafana_url=grafana_link(grafana_url, name, range_),
        api_url=api_link(api_url, name),
    )


# --- Prometheus -----------------------------------------------------------------------------


def _key(metric: dict[str, str]) -> Key | None:
    target, region = metric.get("target"), metric.get("region")
    return None if target is None or region is None else (target, region)


def _number(raw: str) -> float | None:
    """Prometheus sends sample values as strings; "NaN" (no responses: 0/0) means none."""
    v = float(raw)
    return None if math.isnan(v) or math.isinf(v) else v


class Prometheus:
    """The few Prometheus HTTP API calls the dashboard needs."""

    def __init__(self, base_url: str, client: httpx.AsyncClient) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = client

    async def _get(self, path: str, params: dict[str, str]) -> list[dict[str, Any]]:
        result = (await self._data(path, params)).get("result")
        return result if isinstance(result, list) else []

    async def _data(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            resp = await self.client.get(f"{self.base_url}{path}", params=params)
            body = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PrometheusError(f"{type(e).__name__}: {e}") from e
        if not isinstance(body, dict) or body.get("status") != "success":
            err = body.get("error", resp.status_code) if isinstance(body, dict) else body
            raise PrometheusError(f"Prometheus answered {resp.status_code}: {err}")
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    async def vector(self, expr: str) -> list[tuple[dict[str, str], float | None]]:
        """An instant query: (labels, value) per series."""
        result = await self._get("/api/v1/query", {"query": expr})
        return [(s["metric"], _number(s["value"][1])) for s in result]

    async def query(self, expr: str) -> dict[Key, float | None]:
        out: dict[Key, float | None] = {}
        for metric, value in await self.vector(expr):
            if (k := _key(metric)) is not None:
                out[k] = value
        return out

    async def by_region(self, template: str, name: str, range_: str) -> dict[str, float | None]:
        values = await self.query(range_query(template, name, range_))
        return {region: v for (target, region), v in values.items() if target == name}

    async def last_errors(self, name: str) -> dict[str, LastError]:
        out: dict[str, LastError] = {}
        for metric, value in await self.vector(range_query(Q_LAST_ERROR, name, "")):
            region, message = metric.get("region"), metric.get("error")
            if region is None or message is None or value is None:
                continue
            at = datetime.fromtimestamp(value, UTC)
            if region not in out or at > out[region].at:
                out[region] = LastError(message=message, at=at)
        return out

    async def details(self, name: str, range_: str) -> RangeSnapshot | None:
        """One target over one range; None when Prometheus has never heard of it."""
        current = await self.query(f"pulsewatch_up{label_matcher(target=name)}")
        regions = sorted(region for target, region in current if target == name)
        if not regions:
            return None
        uptime, latency, p95, checks, failed, errors = await asyncio.gather(
            self.by_region(Q_RANGE_UPTIME, name, range_),
            self.by_region(Q_RANGE_LATENCY, name, range_),
            self.by_region(Q_RANGE_P95, name, range_),
            self.by_region(Q_RANGE_CHECKS, name, range_),
            self.by_region(Q_RANGE_FAILED, name, range_),
            self.last_errors(name),
        )
        return RangeSnapshot(regions, uptime, latency, p95, checks, failed, errors)

    async def history(
        self, expr: str, start: datetime, end: datetime, step: timedelta
    ) -> dict[Key, list[tuple[float, bool]]]:
        params = {
            "query": expr,
            "start": str(start.timestamp()),
            "end": str(end.timestamp()),
            "step": str(int(step.total_seconds())),
        }
        out: dict[Key, list[tuple[float, bool]]] = {}
        for series in await self._get("/api/v1/query_range", params):
            if (k := _key(series["metric"])) is not None:
                out[k] = [(float(ts), float(v) >= 1) for ts, v in series["values"]]
        return out

    async def series(self, expr: str, grid: list[int]) -> dict[Key, dict[int, float | None]]:
        """A range query over the live chart's grid: {key: {unix second: value or None}}."""
        params = {
            "query": expr,
            "start": str(grid[0]),
            "end": str(grid[-1]),
            "step": str(int(SERIES_STEP.total_seconds())),
        }
        out: dict[Key, dict[int, float | None]] = {}
        for s in await self._get("/api/v1/query_range", params):
            if (k := _key(s["metric"])) is not None:
                out[k] = {round(float(ts)): _number(v) for ts, v in s["values"]}
        return out

    async def alerts(self) -> list[ActiveAlert]:
        """Firing alerts with their summaries (GET /api/v1/alerts), Watchdog left out."""
        out = []
        for a in (await self._data("/api/v1/alerts", {})).get("alerts") or []:
            labels: dict[str, str] = a.get("labels", {})
            name = labels.get("alertname", "")
            if a.get("state") != "firing" or name in HIDDEN_ALERTS:
                continue
            active = a.get("activeAt")
            out.append(
                ActiveAlert(
                    name=name,
                    severity=labels.get("severity", "none"),
                    summary=a.get("annotations", {}).get("summary", name),
                    target=labels.get("target"),
                    region=labels.get("region"),
                    since=datetime.fromisoformat(active) if active else None,
                )
            )
        return out

    async def snapshot(self, now: datetime) -> Snapshot:
        # gather() is typed for up to six awaitables: the instant queries go first.
        instant = asyncio.gather(
            self.query(Q_UP), self.query(Q_LATENCY), self.query(Q_SLOW), self.query(Q_P95)
        )
        (up, latency, slow, p95), history, series, alerts = await asyncio.gather(
            instant,
            self.history(Q_UP, now - LOOKBACK, now, HISTORY_STEP),
            self.series(Q_LATENCY_SERIES, series_grid(now)),
            self.alerts(),
        )
        return Snapshot(
            up={k: v is not None and v >= 1 for k, v in up.items()},
            latency_s={k: v for k, v in latency.items() if v is not None},
            slow=set(slow),
            history=history,
            p95_s={k: v for k, v in p95.items() if v is not None},
            series=series,
            alerts=alerts,
        )


# --- The alert inbox (D-006 step 3) ----------------------------------------------------------


def held_back(alerts: list[dict[str, Any]]) -> list[HeldBack]:
    """Alertmanager's suppressed alerts (GET /api/v2/alerts), with the reason in words."""
    names = {
        a.get("fingerprint"): a.get("labels", {}).get("alertname", "?")
        for a in alerts
        if isinstance(a, dict)
    }
    out = []
    for a in alerts:
        if not isinstance(a, dict):
            continue
        labels: dict[str, str] = a.get("labels") or {}
        status = a.get("status") or {}
        name = labels.get("alertname", "?")
        if status.get("state") != "suppressed" or name in HIDDEN_ALERTS:
            continue
        by = sorted({names.get(fp, "?") for fp in status.get("inhibitedBy") or []})
        known = [b for b in by if b != "?"]
        if known:
            verb = "is" if len(known) == 1 else "are"
            same = " for the same target" if labels.get("target") else ""
            reason = f"Not sent: {' and '.join(known)} {verb} firing{same}."
        elif status.get("silencedBy"):
            reason = "Not sent: silenced in Alertmanager."
        else:
            reason = "Not sent: held back by an inhibition rule."
        out.append(
            HeldBack(
                name=name,
                severity=labels.get("severity", "none"),
                summary=(a.get("annotations") or {}).get("summary", name),
                target=labels.get("target"),
                region=labels.get("region"),
                by=known,
                reason=reason,
            )
        )
    out.sort(
        key=lambda h: (_ALERT_ORDER.get(h.severity, 2), h.name, h.target or "", h.region or "")
    )
    return out


class Upstream:
    """GET a JSON document from Alertmanager or the alert sink."""

    def __init__(self, base_url: str, client: httpx.AsyncClient) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = client

    async def get(self, path: str) -> Any:
        try:
            resp = await self.client.get(
                f"{self.base_url}{path}", headers={"Accept": "application/json"}
            )
            resp.raise_for_status()
            return resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise UpstreamError(f"{type(e).__name__}: {e}") from e


async def read_inbox(
    alertmanager: Upstream, sink: Upstream, now: datetime, inbox_url: str | None = None
) -> AlertInbox:
    """Both sources at once; either can fail without hiding what the other said."""
    am, notes, beat = await asyncio.gather(
        alertmanager.get("/api/v2/alerts"),
        sink.get("/notifications"),
        sink.get("/heartbeat"),
        return_exceptions=True,
    )
    inbox = AlertInbox(
        generated_at=now,
        heartbeat=None,
        notifications=[],
        total=0,
        held_back=[],
        inbox_url=inbox_url,
    )
    if isinstance(am, BaseException):
        log.warning("alertmanager at %s: %s", alertmanager.base_url, am)
        inbox.alertmanager_error = str(am)
    elif isinstance(am, list):
        inbox.held_back = held_back(am)
    sink_error = next((r for r in (notes, beat) if isinstance(r, BaseException)), None)
    if sink_error is not None:
        log.warning("alert sink at %s: %s", sink.base_url, sink_error)
        inbox.alert_sink_error = str(sink_error)
    else:
        cards = notification_cards(notes if isinstance(notes, list) else [])
        inbox.total = len(cards)
        inbox.notifications = [InboxCard.model_validate(c) for c in cards[:INBOX_LIMIT]]
        inbox.heartbeat = HeartbeatStatus.model_validate(
            heartbeat_line(beat if isinstance(beat, dict) else {})
        )
    return inbox


# --- The app --------------------------------------------------------------------------------


def create_app(
    prometheus_url: str = DEFAULT_PROMETHEUS_URL,
    client: httpx.AsyncClient | None = None,
    web_dir: Path = WEB_DIR,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    grafana_url: str | None = DEFAULT_GRAFANA_URL,
    api_url: str | None = DEFAULT_API_URL,
    alertmanager_url: str = DEFAULT_ALERTMANAGER_URL,
    alertsink_url: str = DEFAULT_ALERTSINK_URL,
    inbox_url: str | None = DEFAULT_INBOX_URL,
) -> FastAPI:
    http = client or httpx.AsyncClient(timeout=QUERY_TIMEOUT)
    prometheus = Prometheus(prometheus_url, http)
    alertmanager = Upstream(alertmanager_url, http)
    sink = Upstream(alertsink_url, http)
    app = FastAPI(title="Pulsewatch dashboard", version=__version__, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/status", response_model=DashboardStatus)
    async def status() -> Any:
        """Every target's colour, sentence data and regions, from Prometheus."""
        now = clock()
        try:
            snap = await prometheus.snapshot(now)
        except PrometheusError as e:
            log.warning("prometheus at %s: %s", prometheus.base_url, e)
            return JSONResponse(
                status_code=503, content={"detail": f"Prometheus is unreachable: {e}"}
            )
        return build_status(snap, now, grafana_url=grafana_url)

    @app.get(
        "/api/targets/{name}",
        response_model=TargetDetails,
        responses={404: {"description": "No region reports this target."}},
    )
    async def details(
        name: str,
        range_: Annotated[Range, Query(alias="range", description="1h, 24h or 7d.")] = "24h",
    ) -> Any:
        """One target's details over a range: per-region uptime, latency, checks, last error."""
        now = clock()
        try:
            snap = await prometheus.details(name, range_)
        except PrometheusError as e:
            log.warning("prometheus at %s: %s", prometheus.base_url, e)
            return JSONResponse(
                status_code=503, content={"detail": f"Prometheus is unreachable: {e}"}
            )
        if snap is None:
            raise HTTPException(status_code=404, detail=f"no region reports target '{name}'")
        return build_details(name, range_, snap, now, grafana_url, api_url)

    @app.get("/api/alerts", response_model=AlertInbox)
    async def alerts() -> Any:
        """The alert inbox: notifications the sink received, the heartbeat, and the alerts
        Alertmanager holds back. Always 200; a source that can't be read is named in
        alertmanager_error or alert_sink_error."""
        return await read_inbox(alertmanager, sink, clock(), inbox_url)

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon() -> Response:
        return Response(_FAVICON, media_type="image/svg+xml")

    if (web_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")
    else:
        log.warning("no frontend build in %s; serving a placeholder page", web_dir)

        @app.get("/", include_in_schema=False)
        def not_built() -> HTMLResponse:
            return HTMLResponse(NOT_BUILT_HTML, status_code=503)

    return app


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # Not DASHBOARD_PORT: with service links on, a Service named "dashboard" sets that to
    # tcp://<ip>:<port> (the PULSEWATCH_PORT lesson in docs/GUIDE.md, section 9).
    host = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
    port = int(os.environ.get("DASHBOARD_LISTEN_PORT", str(DEFAULT_PORT)))
    url = os.environ.get("DASHBOARD_PROMETHEUS_URL", DEFAULT_PROMETHEUS_URL)
    # Where the "Open Grafana" link points: an address for the viewer's browser, not for
    # this service (compose and `make k8s-forward` both publish Grafana on :3000).
    grafana = os.environ.get("DASHBOARD_GRAFANA_URL", DEFAULT_GRAFANA_URL) or None
    # Where the details panel's "probe results" link points (empty hides it).
    api = os.environ.get("DASHBOARD_API_URL", DEFAULT_API_URL) or None
    # The alert inbox: the two services it reads, and the sink page's link (empty hides it).
    am = os.environ.get("DASHBOARD_ALERTMANAGER_URL", DEFAULT_ALERTMANAGER_URL)
    sink = os.environ.get("DASHBOARD_ALERTSINK_URL", DEFAULT_ALERTSINK_URL)
    inbox = os.environ.get("DASHBOARD_INBOX_URL", DEFAULT_INBOX_URL) or None
    log.info(
        "dashboard on %s:%d, reading Prometheus at %s, Alertmanager at %s, the alert sink at %s",
        host,
        port,
        url,
        am,
        sink,
    )
    app = create_app(
        url,
        grafana_url=grafana,
        api_url=api,
        alertmanager_url=am,
        alertsink_url=sink,
        inbox_url=inbox,
    )
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    run()

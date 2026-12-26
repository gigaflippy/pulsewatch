"""The Pulsewatch dashboard: `pulsewatch-dashboard` (DECISIONS.md, D-006).

A small FastAPI service in the monitoring namespace (and in compose). It serves the
frontend (frontend/, built by Vite into pulsewatch/web/) and one JSON endpoint the page
polls, GET /api/status.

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
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_serializer

from pulsewatch import __version__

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
    regions: list[RegionStatus]

    @field_serializer("since")
    def _since(self, v: datetime | None) -> str | None:
        return _iso(v)


class DashboardStatus(BaseModel):
    generated_at: datetime = Field(json_schema_extra={"format": "date-time"})
    lookback_hours: int = Field(description="How far back `since` is looked up.", examples=[24])
    targets: list[TargetStatus] = Field(
        description="Worst first (down, degraded, up), then by name. Empty when no probe "
        "agent reports (ProbeAgentsAbsent)."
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
    snap: Snapshot, now: datetime, lookback: timedelta = LOOKBACK, step: timedelta = HISTORY_STEP
) -> DashboardStatus:
    window_start = (now - lookback).timestamp()
    by_target: dict[str, list[RegionStatus]] = {}
    for (target, region), up in sorted(snap.up.items()):
        latency = snap.latency_s.get((target, region))
        by_target.setdefault(target, []).append(
            RegionStatus(
                region=region,
                up=up,
                since=run_start(
                    snap.history.get((target, region), []),
                    up,
                    window_start,
                    step.total_seconds(),
                ),
                latency_ms=None if latency is None else round(latency * 1000, 1),
                slow=(target, region) in snap.slow,
            )
        )
    targets = []
    for name, regions in by_target.items():
        state = classify(regions)
        latencies = [r.latency_ms for r in regions if r.latency_ms is not None]
        targets.append(
            TargetStatus(
                name=name,
                state=state,
                since=target_since(state, regions),
                latency_ms=round(sum(latencies) / len(latencies), 1) if latencies else None,
                regions=regions,
            )
        )
    targets.sort(key=lambda t: (_SEVERITY[t.state], t.name))
    return DashboardStatus(
        generated_at=now, lookback_hours=int(lookback.total_seconds() // 3600), targets=targets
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
        try:
            resp = await self.client.get(f"{self.base_url}{path}", params=params)
            body = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PrometheusError(f"{type(e).__name__}: {e}") from e
        if not isinstance(body, dict) or body.get("status") != "success":
            err = body.get("error", resp.status_code) if isinstance(body, dict) else body
            raise PrometheusError(f"Prometheus answered {resp.status_code}: {err}")
        result = body["data"]["result"]
        return result if isinstance(result, list) else []

    async def query(self, expr: str) -> dict[Key, float | None]:
        out: dict[Key, float | None] = {}
        for series in await self._get("/api/v1/query", {"query": expr}):
            if (k := _key(series["metric"])) is not None:
                out[k] = _number(series["value"][1])
        return out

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

    async def snapshot(self, now: datetime) -> Snapshot:
        up, latency, slow, history = await asyncio.gather(
            self.query(Q_UP),
            self.query(Q_LATENCY),
            self.query(Q_SLOW),
            self.history(Q_UP, now - LOOKBACK, now, HISTORY_STEP),
        )
        return Snapshot(
            up={k: v is not None and v >= 1 for k, v in up.items()},
            latency_s={k: v for k, v in latency.items() if v is not None},
            slow=set(slow),
            history=history,
        )


# --- The app --------------------------------------------------------------------------------


def create_app(
    prometheus_url: str = DEFAULT_PROMETHEUS_URL,
    client: httpx.AsyncClient | None = None,
    web_dir: Path = WEB_DIR,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    http = client or httpx.AsyncClient(timeout=QUERY_TIMEOUT)
    prometheus = Prometheus(prometheus_url, http)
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
        return build_status(snap, now)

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
    log.info("dashboard on %s:%d, reading Prometheus at %s", host, port, url)
    uvicorn.run(create_app(url), host=host, port=port, log_level="warning")


if __name__ == "__main__":
    run()

"""HTTP API."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from importlib.resources import files
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, field_serializer

from pulsewatch import __version__
from pulsewatch.config import Settings, Target, load_targets
from pulsewatch.metrics import Metrics
from pulsewatch.probe import ProbeResult
from pulsewatch.scheduler import Scheduler
from pulsewatch.storage import Storage

log = logging.getLogger(__name__)

# The brand mark (docs/brand/favicon.svg), shipped inside the package so the image has it.
_FAVICON = files("pulsewatch").joinpath("static/favicon.svg").read_bytes()


def _ms(v: float | None) -> float | None:
    """Milliseconds to 0.1 ms: '95.3', not '95.31234567891234'."""
    return None if v is None else round(v, 1)


def _pct(v: float | None) -> float | None:
    """Percent to 3 decimals, enough to tell 99.999 from 100."""
    return None if v is None else round(v, 3)


# Response models. They only describe what the endpoints already returned as plain dicts,
# so the JSON is unchanged; /docs now shows real field names and types (issue #50).


class Health(BaseModel):
    status: str = Field(description='Always "ok" when the agent answers.', examples=["ok"])
    region: str = Field(description="Region this agent probes from.", examples=["eu-sim"])
    version: str = Field(description="Pulsewatch version.", examples=[__version__])


class ProbeResultOut(BaseModel):
    """One probe of one target from one region."""

    target: str = Field(description="Target name from targets.yaml.", examples=["example"])
    region: str = Field(description="Region the probe ran from.", examples=["eu-sim"])
    timestamp: datetime = Field(
        description="When the probe started (UTC, ISO 8601).",
        # The serializer below returns a str, which would hide the format in the docs.
        json_schema_extra={"format": "date-time"},
        examples=["2026-12-13T14:02:00.123456+00:00"],
    )
    up: bool = Field(description="True if the response status was one of expected_status.")
    status_code: int | None = Field(
        description="HTTP status code; null if no response arrived.", examples=[200]
    )
    latency_ms: float | None = Field(
        description="Time to the full response in milliseconds; null if no response arrived.",
        examples=[123.4],
    )
    error: str | None = Field(
        description=(
            "Why the probe counts as down; null when up. A connection or protocol "
            'failure reads "ErrorClass: reason", at most 200 characters.'
        ),
        examples=[None, "timeout", "unexpected status 503", "ConnectError: Connection refused"],
    )

    @field_serializer("timestamp")
    def _iso(self, v: datetime) -> str:
        # Keep the "+00:00" form the API has always returned (pydantic would write "Z").
        return v.isoformat()

    @classmethod
    def of(cls, r: ProbeResult) -> ProbeResultOut:
        return cls(
            target=r.target,
            region=r.region,
            timestamp=r.timestamp,
            up=r.up,
            status_code=r.status_code,
            latency_ms=_ms(r.latency_ms),
            error=r.error,
        )


class TargetStatus(BaseModel):
    """Uptime and latency of one target over the requested window, from this region."""

    target: str = Field(examples=["example"])
    window_seconds: int = Field(description="Length of the window.", examples=[3600])
    checks: int = Field(description="Probes run in the window.", examples=[120])
    uptime_percent: float | None = Field(
        description="Share of probes that were up; null if there were no probes.",
        examples=[99.167],
    )
    latency_p50_ms: float | None = Field(
        description="Median latency of probes that got a response.", examples=[110.2]
    )
    latency_p95_ms: float | None = Field(
        description="95th percentile latency of probes that got a response.", examples=[180.9]
    )
    last: ProbeResultOut | None = Field(description="Most recent probe, at any time.")


class ErrorDetail(BaseModel):
    detail: str = Field(examples=["unknown target 'banana'"])


_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorDetail, "description": "No target with this name in targets.yaml."}
}


def create_app(
    settings: Settings | None = None,
    targets: list[Target] | None = None,
    client: httpx.AsyncClient | None = None,
) -> FastAPI:
    settings = settings or Settings()
    if targets is None:
        targets = load_targets(settings.targets_file)
        # Say which file and which targets, so a wrong mount (e.g. the example file
        # instead of your own) shows up in the first lines of the log.
        log.info(
            "loaded %d target(s) from %s: %s",
            len(targets),
            settings.targets_file,
            ", ".join(t.name for t in targets),
        )
    by_name = {t.name: t for t in targets}
    storage = Storage(settings.db_path)
    metrics = Metrics()
    metrics.register_targets(targets, settings.region)
    scheduler = Scheduler(
        targets,
        storage,
        metrics,
        region=settings.region,
        retention=timedelta(hours=settings.retention_hours),
        client=client,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if settings.scheduler_enabled:
            await scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()
            storage.close()

    # docs_url/redoc_url off: the routes below serve the same pages with the Pulsewatch
    # favicon and tab title instead of FastAPI's.
    app = FastAPI(
        title="Pulsewatch",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.state.storage = storage
    app.state.scheduler = scheduler
    app.state.metrics = metrics

    def _get_target(name: str) -> Target:
        if name not in by_name:
            raise HTTPException(status_code=404, detail=f"unknown target '{name}'")
        return by_name[name]

    @app.get("/healthz")
    def healthz() -> Health:
        """Liveness check: the agent is running."""
        return Health(status="ok", region=settings.region, version=__version__)

    @app.get("/targets")
    def list_targets() -> list[Target]:
        """The targets this agent probes, as loaded from targets.yaml."""
        return targets

    @app.get("/status")
    def status(
        window: int = Query(
            3600, ge=60, le=7 * 24 * 3600, description="Window length in seconds (1 min to 7 days)."
        ),
    ) -> list[TargetStatus]:
        """Uptime and p50/p95 latency of every target over the window, from this region only."""
        out = []
        for t in targets:
            s = storage.stats(t.name, timedelta(seconds=window))
            out.append(
                TargetStatus(
                    target=s.target,
                    window_seconds=s.window_seconds,
                    checks=s.checks,
                    uptime_percent=_pct(s.uptime_percent),
                    latency_p50_ms=_ms(s.latency_p50_ms),
                    latency_p95_ms=_ms(s.latency_p95_ms),
                    last=ProbeResultOut.of(s.last) if s.last else None,
                )
            )
        return out

    @app.get("/targets/{name}/results", responses=_NOT_FOUND)
    def results(
        name: str, limit: int = Query(50, ge=1, le=1000, description="Most results to return.")
    ) -> list[ProbeResultOut]:
        """Recent probe results for one target, newest first."""
        _get_target(name)
        return [ProbeResultOut.of(r) for r in storage.recent(name, limit)]

    @app.post("/targets/{name}/check", responses=_NOT_FOUND)
    async def check_now(name: str) -> ProbeResultOut:
        """Run one probe immediately (useful for testing a target)."""
        target = _get_target(name)
        return ProbeResultOut.of(await scheduler.run_once(target))

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon() -> Response:
        return Response(_FAVICON, media_type="image/svg+xml")

    @app.get("/docs", include_in_schema=False)
    def docs() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title="Pulsewatch API",
            swagger_favicon_url="/favicon.svg",
        )

    @app.get("/redoc", include_in_schema=False)
    def redoc() -> HTMLResponse:
        return get_redoc_html(
            openapi_url="/openapi.json",
            title="Pulsewatch API",
            redoc_favicon_url="/favicon.svg",
        )

    @app.get("/metrics")
    def prometheus_metrics() -> Response:
        return Response(generate_latest(metrics.registry), media_type=CONTENT_TYPE_LATEST)

    return app

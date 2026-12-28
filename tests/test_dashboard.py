"""The dashboard service: colour rules, Prometheus reading, and the HTTP app."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pulsewatch.dashboard as dash
from pulsewatch.dashboard import (
    HISTORY_STEP,
    LOOKBACK,
    Q_LATENCY,
    Q_LATENCY_SERIES,
    Q_P95,
    Q_SLOW,
    Q_UP,
    SERIES_POINTS,
    ActiveAlert,
    RegionStatus,
    Snapshot,
    build_status,
    classify,
    create_app,
    run_start,
    series_grid,
    sort_alerts,
    target_since,
    uptime_percent,
)
from tests.helpers import load_script

NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
T0 = (NOW - LOOKBACK).timestamp()
STEP = HISTORY_STEP.total_seconds()
ROOT = Path(__file__).resolve().parent.parent
GRID = series_grid(NOW)


def region(name="eu", up=True, since=None, slow=False, latency=None):
    return RegionStatus(region=name, up=up, since=since, latency_ms=latency, slow=slow)


def at(hh: int, mm: int) -> datetime:
    return NOW.replace(hour=hh, minute=mm)


def series(*runs: tuple[bool, int]) -> list[tuple[float, bool]]:
    """Minute samples over the lookback: runs of (value, minutes), oldest first."""
    out, ts = [], T0
    for value, minutes in runs:
        for _ in range(minutes):
            out.append((ts, value))
            ts += STEP
    return out


# --- the colour rule ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("regions", "state"),
    [
        ([region("eu"), region("us")], "up"),
        ([region("eu")], "up"),
        ([region("eu"), region("us", up=False)], "degraded"),
        ([region("eu"), region("us", slow=True)], "degraded"),
        ([region("eu", up=False), region("us", up=False)], "down"),
        ([region("eu", up=False)], "down"),
        # Down everywhere wins over slow, like TargetDown inhibits TargetSlow.
        ([region("eu", up=False, slow=True)], "down"),
    ],
)
def test_classify_follows_the_alert_conditions(regions, state):
    assert classify(regions) == state


def test_run_start():
    total = int(LOOKBACK.total_seconds() // STEP)
    # Up for the whole window: older than the lookback, so unknown.
    assert run_start(series((True, total)), True, T0, STEP) is None
    # Went down 10 minutes ago.
    points = series((True, total - 10), (False, 10))
    assert run_start(points, False, T0, STEP) == datetime.fromtimestamp(points[-10][0], UTC)
    # The series only began inside the window: the run starts at its first sample.
    late = [(T0 + 600, False), (T0 + 660, False)]
    assert run_start(late, False, T0, STEP) == datetime.fromtimestamp(T0 + 600, UTC)
    # The instant value is newer than the last range sample: no point to anchor on.
    assert run_start(points, True, T0, STEP) is None
    assert run_start([], True, T0, STEP) is None


def test_target_since():
    a, b = at(14, 2), at(14, 30)
    # down/up: since the last region joined the state; unknown regions are older.
    assert target_since("down", [region(up=False, since=a), region(up=False, since=b)]) == b
    assert target_since("down", [region(up=False, since=None), region(up=False, since=a)]) == a
    assert target_since("up", [region(since=None)]) is None
    # degraded: the first region still down; one down longer than the lookback is unknown.
    down_a, down_b = region("eu", up=False, since=a), region("us", up=False, since=b)
    assert target_since("degraded", [down_a, down_b, region("ap", since=b)]) == a
    assert target_since("degraded", [down_a, region("us", up=False, since=None)]) is None
    # degraded only because of TargetSlow: no start time.
    assert target_since("degraded", [region(slow=True, since=a)]) is None


def test_build_status_partition():
    """The chaos experiment: us-sim loses example, eu-sim still sees it."""
    total = int(LOOKBACK.total_seconds() // STEP)
    snap = Snapshot(
        up={
            ("example", "eu-sim"): True,
            ("example", "us-sim"): False,
            ("blackhole", "eu-sim"): False,
            ("blackhole", "us-sim"): False,
            ("fine", "eu-sim"): True,
        },
        latency_s={("example", "eu-sim"): 0.1204, ("fine", "eu-sim"): 0.05},
        slow=set(),
        history={
            ("example", "us-sim"): series((True, total - 58), (False, 58)),
            ("example", "eu-sim"): series((True, total)),
        },
    )
    out = build_status(snap, NOW)
    assert out.lookback_hours == 24
    # Worst first, then by name.
    assert [(t.name, t.state) for t in out.targets] == [
        ("blackhole", "down"),
        ("example", "degraded"),
        ("fine", "up"),
    ]
    example = out.targets[1]
    assert [r.region for r in example.regions] == ["eu-sim", "us-sim"]
    eu, us = example.regions
    assert (eu.up, eu.since, eu.latency_ms) == (True, None, 120.4)
    assert us.up is False and us.latency_ms is None
    assert us.since is not None and NOW - us.since == timedelta(minutes=58)
    assert example.since == us.since
    assert example.latency_ms == 120.4
    assert out.targets[0].latency_ms is None and out.targets[0].since is None


def test_build_status_latency_is_mean_of_regions_and_empty_when_no_agents():
    snap = Snapshot(
        up={("a", "eu"): True, ("a", "us"): True},
        latency_s={("a", "eu"): 0.1, ("a", "us"): 0.3},
        slow={("a", "us")},
        history={},
    )
    [a] = build_status(snap, NOW).targets
    assert a.state == "degraded" and a.latency_ms == 200.0
    assert [r.slow for r in a.regions] == [False, True]
    assert build_status(Snapshot({}, {}, set(), {}), NOW).targets == []


def test_json_shape():
    snap = Snapshot(
        up={("a", "eu"): False},
        latency_s={},
        slow=set(),
        history={("a", "eu"): [(T0 + 3600, False)]},
    )
    body = json.loads(build_status(snap, NOW).model_dump_json())
    assert body["generated_at"] == "2026-12-26T15:00:00+00:00"
    [t] = body["targets"]
    assert t["since"] == t["regions"][0]["since"] == "2026-12-25T16:00:00+00:00"
    assert t["state"] == "down"


# --- Prometheus -----------------------------------------------------------------------------


def vector(*rows: tuple[dict[str, str], str]) -> dict:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": m, "value": [NOW.timestamp(), v]} for m, v in rows],
        },
    }


def fake_prometheus(
    responses: dict[str, dict | httpx.Response], seen: list[httpx.Request] | None = None
) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        answer = responses[request.url.params.get("query", request.url.path)]
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def healthy_responses() -> dict[str, dict | httpx.Response]:
    eu = {"target": "example", "region": "eu-sim"}
    us = {"target": "example", "region": "us-sim"}
    down_at = NOW - timedelta(minutes=5)
    return {
        Q_UP: {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {"metric": eu, "values": [[T0 + 60, "1"], [NOW.timestamp(), "1"]]},
                    {
                        "metric": us,
                        "values": [[T0 + 60, "1"], [down_at.timestamp(), "0"]],
                    },
                    {"metric": {"__name__": "unlabelled"}, "values": [[T0, "1"]]},
                ],
            },
        },
        Q_LATENCY: vector((eu, "0.25"), (us, "NaN")),
        Q_SLOW: vector(({"alertname": "TargetSlow", **eu}, "1")),
        Q_P95: vector((eu, "0.41"), (us, "NaN")),
        Q_LATENCY_SERIES: {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {"metric": eu, "values": [[GRID[-2], "0.2"], [GRID[-1], "0.25"]]},
                    {"metric": us, "values": [[GRID[-1], "NaN"]]},
                    {"metric": {}, "values": [[GRID[-1], "1"]]},
                ],
            },
        },
        "/api/v1/alerts": {
            "status": "success",
            "data": {
                "alerts": [
                    {
                        "labels": {"alertname": "Watchdog", "severity": "none"},
                        "annotations": {"summary": "heartbeat"},
                        "state": "firing",
                        "activeAt": "2026-12-26T10:00:00Z",
                    },
                    {
                        "labels": {
                            "alertname": "TargetDownInSomeRegions",
                            "severity": "warn",
                            **us,
                        },
                        "annotations": {"summary": "example is down from us-sim but up elsewhere"},
                        "state": "firing",
                        "activeAt": "2026-12-26T14:55:00Z",
                    },
                    {
                        "labels": {"alertname": "TargetSlow", "severity": "warn", **eu},
                        "annotations": {},
                        "state": "pending",
                        "activeAt": "2026-12-26T14:58:00Z",
                    },
                    {"labels": {"alertname": "Odd"}, "state": "firing"},
                ]
            },
        },
    }


def instant_and_range(responses: dict[str, dict | httpx.Response]) -> httpx.AsyncClient:
    """Q_UP is asked twice: as an instant vector and as a range; answer each in kind."""
    matrix = responses[Q_UP]

    def handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params.get("query")
        if q == Q_UP and request.url.path == "/api/v1/query":
            assert isinstance(matrix, dict)
            rows = [(s["metric"], s["values"][-1][1]) for s in matrix["data"]["result"]]
            return httpx.Response(200, json=vector(*rows))
        answer = responses[request.url.params.get("query", request.url.path)]
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_snapshot_reads_every_query():
    prom = dash.Prometheus("http://prom:9090/", instant_and_range(healthy_responses()))
    snap = await prom.snapshot(NOW)
    eu, us = ("example", "eu-sim"), ("example", "us-sim")
    assert snap.up == {eu: True, us: False}
    assert snap.latency_s == {eu: 0.25}  # NaN (no responses) is dropped
    assert snap.slow == {eu}
    assert snap.history[us][-1] == ((NOW - timedelta(minutes=5)).timestamp(), False)
    assert prom.base_url == "http://prom:9090"
    assert snap.p95_s == {eu: 0.41}
    assert snap.series == {eu: {GRID[-2]: 0.2, GRID[-1]: 0.25}, us: {GRID[-1]: None}}
    # Watchdog and pending alerts are left out; a missing summary falls back to the name.
    assert [(a.name, a.severity, a.target, a.region) for a in snap.alerts] == [
        ("TargetDownInSomeRegions", "warn", "example", "us-sim"),
        ("Odd", "none", None, None),
    ]
    assert snap.alerts[0].since == datetime(2026, 12, 26, 14, 55, tzinfo=UTC)
    assert snap.alerts[1].summary == "Odd" and snap.alerts[1].since is None


def test_series_grid_is_aligned_and_ten_minutes_long():
    assert len(GRID) == SERIES_POINTS == 40
    assert GRID[-1] == int(NOW.timestamp())
    assert GRID[-1] - GRID[0] == 39 * 15
    off = series_grid(NOW + timedelta(seconds=7))
    assert off == GRID


async def test_series_asks_for_the_grid_at_fifteen_second_steps():
    seen: list[httpx.Request] = []
    prom = dash.Prometheus("http://prom:9090", fake_prometheus(healthy_responses(), seen))
    await prom.series(Q_LATENCY_SERIES, GRID)
    [req] = seen
    assert req.url.params["step"] == "15"
    assert (req.url.params["start"], req.url.params["end"]) == (str(GRID[0]), str(GRID[-1]))


async def test_alerts_without_data():
    empty = {"status": "success", "data": {}}
    prom = dash.Prometheus("http://prom:9090", fake_prometheus({"/api/v1/alerts": empty}))
    assert await prom.alerts() == []
    odd = {"status": "success", "data": "x"}
    prom = dash.Prometheus("http://prom:9090", fake_prometheus({"/api/v1/alerts": odd}))
    assert await prom.alerts() == []


def test_uptime_percent():
    assert uptime_percent([]) is None
    assert uptime_percent([(0, True), (60, True), (120, False)]) == 66.667


def test_sort_alerts_pages_first_then_oldest():
    def alert(name, severity, minute=None):
        since = None if minute is None else at(14, minute)
        return ActiveAlert(name=name, severity=severity, summary=name, since=since)

    out = sort_alerts(
        [
            alert("w-new", "warn", 50),
            alert("x", "none"),
            alert("p", "page", 55),
            alert("w", "warn", 1),
        ]
    )
    assert [a.name for a in out] == ["p", "w", "w-new", "x"]


def test_build_status_live_fields():
    eu, us = ("a", "eu"), ("a", "us")
    alert = ActiveAlert(name="TargetSlow", severity="warn", summary="slow", target="a")
    snap = Snapshot(
        up={eu: True, us: False},
        latency_s={eu: 0.1},
        slow=set(),
        history={eu: [(T0, True), (T0 + 60, True)], us: [(T0, True), (T0 + 60, False)]},
        p95_s={eu: 0.4123},
        series={eu: {GRID[0]: 0.1, GRID[-1]: 0.12345}, us: {GRID[-1]: None}},
        alerts=[alert],
    )
    out = build_status(snap, NOW, grafana_url="http://g:3000")
    assert out.regions == ["eu", "us"]
    assert out.series_start == datetime.fromtimestamp(GRID[0], UTC)
    assert out.series_step_seconds == 15
    assert out.grafana_url == "http://g:3000"
    assert out.alerts == [alert]
    [t] = out.targets
    assert t.uptime_percent == 75.0
    r_eu, r_us = t.regions
    assert r_eu.p95_ms == 412.3 and r_us.p95_ms is None
    assert len(r_eu.latency_series) == 40
    assert r_eu.latency_series[0] == 100.0 and r_eu.latency_series[-1] == 123.5
    assert r_eu.latency_series[1] is None
    assert r_us.latency_series == [None] * 40


async def test_history_asks_for_the_lookback_at_one_minute_steps():
    seen: list[httpx.Request] = []
    prom = dash.Prometheus("http://prom:9090", fake_prometheus(healthy_responses(), seen))
    await prom.history(Q_UP, NOW - LOOKBACK, NOW, HISTORY_STEP)
    [req] = seen
    assert req.url.path == "/api/v1/query_range"
    assert req.url.params["step"] == "60"
    assert float(req.url.params["end"]) - float(req.url.params["start"]) == 86400


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx.Response(400, json={"status": "error", "error": "bad query"}), "400: bad query"),
        (httpx.Response(502, text="<html>bad gateway</html>"), "JSONDecodeError"),
        (httpx.Response(200, json=["not", "a", "dict"]), "200: ['not', 'a', 'dict']"),
    ],
)
async def test_prometheus_errors(answer, message):
    prom = dash.Prometheus("http://prom:9090", fake_prometheus({Q_SLOW: answer}))
    with pytest.raises(dash.PrometheusError, match=message.replace("[", r"\[")):
        await prom.query(Q_SLOW)


async def test_prometheus_unreachable():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    prom = dash.Prometheus(
        "http://prom:9090", httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    )
    with pytest.raises(dash.PrometheusError, match="ConnectError: Connection refused"):
        await prom.query(Q_UP)


async def test_non_list_result_counts_as_empty():
    odd = {"status": "success", "data": {"resultType": "scalar", "result": [0, "1"]}}
    prom = dash.Prometheus("http://prom:9090", fake_prometheus({"scalar": odd}))
    # A scalar result is a list too, but has no labelled series; a string result is not.
    weird = {"status": "success", "data": {"resultType": "string", "result": "x"}}
    prom2 = dash.Prometheus("http://prom:9090", fake_prometheus({"s": weird}))
    assert await prom2._get("/api/v1/query", {"query": "s"}) == []
    assert await prom._get("/api/v1/query", {"query": "scalar"}) == [0, "1"]


# --- the app ------------------------------------------------------------------------------


@pytest.fixture
def web(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html><title>Pulsewatch</title>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log('hi')")
    return tmp_path


def app_client(responses, web_dir: Path) -> TestClient:
    return TestClient(
        create_app("http://prom:9090", instant_and_range(responses), web_dir, clock=lambda: NOW)
    )


def test_status_endpoint(web):
    with app_client(healthy_responses(), web) as c:
        r = c.get("/api/status")
    assert r.status_code == 200
    [t] = r.json()["targets"]
    assert t["name"] == "example" and t["state"] == "degraded"
    assert t["since"] == "2026-12-26T14:55:00+00:00"
    assert [x["region"] for x in t["regions"]] == ["eu-sim", "us-sim"]


def test_status_503_when_prometheus_fails(web, caplog):
    responses = healthy_responses()
    responses[Q_SLOW] = httpx.Response(503, text="down")
    with app_client(responses, web) as c, caplog.at_level("WARNING", "pulsewatch.dashboard"):
        r = c.get("/api/status")
    assert r.status_code == 503
    assert r.json()["detail"].startswith("Prometheus is unreachable: ")
    assert any("prometheus at http://prom:9090" in m for m in caplog.messages)


def test_serves_the_frontend_with_security_headers(web):
    with app_client(healthy_responses(), web) as c:
        index = c.get("/")
        asset = c.get("/assets/app.js")
        icon = c.get("/favicon.svg")
        health = c.get("/healthz")
    assert index.status_code == 200 and "<title>Pulsewatch</title>" in index.text
    assert asset.status_code == 200
    assert icon.headers["content-type"] == "image/svg+xml"
    assert icon.content == (Path(dash.__file__).parent / "static" / "favicon.svg").read_bytes()
    assert health.json() == {"status": "ok"}
    for r in (index, asset, icon, health):
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert r.headers["x-content-type-options"] == "nosniff"


def test_placeholder_when_frontend_is_not_built(tmp_path, caplog):
    with caplog.at_level("WARNING", "pulsewatch.dashboard"):
        c = app_client(healthy_responses(), tmp_path)
    with c:
        r = c.get("/")
        api = c.get("/api/status")
    assert r.status_code == 503 and "npm run build" in r.text
    assert api.status_code == 200
    assert any("no frontend build" in m for m in caplog.messages)


def test_default_client_and_clock():
    app = create_app(web_dir=Path("/nonexistent"))
    assert isinstance(app, FastAPI)


def test_run_reads_env_and_hands_off_to_uvicorn(monkeypatch):
    monkeypatch.setenv("DASHBOARD_HOST", "127.0.0.1")
    monkeypatch.setenv("DASHBOARD_LISTEN_PORT", "8123")
    monkeypatch.setenv("DASHBOARD_PROMETHEUS_URL", "http://p:1")
    captured: dict = {}

    def fake_run(app, host, port, log_level):
        captured.update(app=app, host=host, port=port)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    dash.run()
    assert captured["app"].title == "Pulsewatch dashboard"
    assert (captured["host"], captured["port"]) == ("127.0.0.1", 8123)


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (None, "http://localhost:3000"),
        ("http://grafana.lan:3000", "http://grafana.lan:3000"),
        ("", None),
    ],
)
def test_run_reads_the_grafana_link(monkeypatch, env, expected):
    if env is None:
        monkeypatch.delenv("DASHBOARD_GRAFANA_URL", raising=False)
    else:
        monkeypatch.setenv("DASHBOARD_GRAFANA_URL", env)
    seen: dict = {}
    monkeypatch.setattr(dash, "create_app", lambda url, **kw: seen.update(g=kw["grafana_url"]))
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    dash.run()
    assert seen["g"] == expected


def test_entry_point_is_declared():
    pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
    assert 'pulsewatch-dashboard = "pulsewatch.dashboard:run"' in pyproject
    assert '"src/pulsewatch/web/**"' in pyproject


# --- scripts/dashboard_assets.py ------------------------------------------------------------

assets = load_script("dashboard_assets")

PAGE = {
    "/": b'<title>Pulsewatch</title><link rel="icon" href="/favicon.svg">'
    b'<script src="/assets/index-a1.js"></script><link href="/assets/index-b2.css">',
    "/favicon.svg": b"<svg/>",
    "/assets/index-a1.js": b"\"data:image/svg+xml,%3csvg aria-label='Pulsewatch'%3e\","
    b"\"data:image/svg+xml,%3csvg aria-label='Pulsewatch'%3e\"",
    "/assets/index-b2.css": b"url(/assets/space-grotesk-latin-400-normal-e5.woff2)"
    b"url(/assets/space-grotesk-latin-600-normal-f6.woff2)"
    b"url(/assets/inter-latin-400-normal-c3.woff2)"
    b"url(/assets/inter-latin-600-normal-d4.woff2)",
    "/assets/inter-latin-400-normal-c3.woff2": b"wOF2",
    "/assets/inter-latin-600-normal-d4.woff2": b"wOF2",
    "/assets/space-grotesk-latin-400-normal-e5.woff2": b"wOF2",
    "/assets/space-grotesk-latin-600-normal-f6.woff2": b"wOF2",
}


def fake_get(page: dict[str, bytes]):
    def get(url: str) -> bytes:
        path = url.removeprefix("http://d")
        if path not in page:
            raise OSError("HTTP Error 404: Not Found")
        return page[path]

    return get


def test_assets_crawl_follows_css_and_js():
    seen, problems = assets.crawl("http://d", fake_get(PAGE))
    assert problems == []
    assert len(seen) == 6


def test_assets_crawl_reports_what_is_missing():
    page = dict(PAGE)
    del page["/assets/space-grotesk-latin-600-normal-f6.woff2"]
    page["/"] = page["/"].replace(b"<title>Pulsewatch</title>", b"")
    page["/assets/index-a1.js"] = b"\"data:image/svg+xml,%3csvg aria-label='Pulsewatch'%3e\""
    _, problems = assets.crawl("http://d", fake_get(page))
    assert problems[0] == "page title is not Pulsewatch"
    assert any("space-grotesk-latin-600" in p and "404" in p for p in problems)
    assert any(p.startswith("no font 600") for p in problems)
    assert problems[-1] == "the script has 1 of the 2 brand marks (light and dark)"


def test_assets_favicon_checks():
    no_icon = {**PAGE, "/": PAGE["/"].replace(b"/favicon.svg", b"/x.svg")}
    assert "page has no /favicon.svg icon" in assets.crawl("http://d", fake_get(no_icon))[1]
    bad_icon = {**PAGE, "/favicon.svg": b"<html>"}
    assert "/favicon.svg is not an SVG" in assets.crawl("http://d", fake_get(bad_icon))[1]


def test_assets_main_against_a_live_dashboard(web, capsys):
    """The real fetch() and main(), against the app serving a minimal build."""
    for path, body in PAGE.items():
        if path.startswith("/assets/"):
            (web / path.lstrip("/")).write_bytes(body)
    (web / "assets" / "index-a1.js").write_bytes(PAGE["/assets/index-a1.js"])
    (web / "index.html").write_bytes(PAGE["/"])
    app = create_app("http://prom:9090", instant_and_range(healthy_responses()), web)
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        assert assets.main([f"http://127.0.0.1:{port}/"]) == 0
        assert "all 6 assets" in capsys.readouterr().out
        (web / "assets" / "index-b2.css").unlink()
        assert assets.main([f"http://127.0.0.1:{port}"]) == 1
        assert "::error title=dashboard assets::/assets/index-b2.css" in capsys.readouterr().out
    finally:
        server.should_exit = True
        thread.join(5)


# --- wiring: compose, Kubernetes, image, CI, Dependabot -------------------------------------


def _yaml(path: Path) -> list[dict]:
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def test_compose_and_kubernetes_agree():
    [compose] = _yaml(ROOT / "docker-compose.yml")
    svc = compose["services"]["dashboard"]
    assert svc["entrypoint"] == ["pulsewatch-dashboard"]
    assert svc["ports"] == [f"127.0.0.1:{dash.DEFAULT_PORT}:{dash.DEFAULT_PORT}"]
    assert str(dash.DEFAULT_PORT) in svc["healthcheck"]["test"][-1]
    docs = _yaml(ROOT / "deploy" / "k8s" / "monitoring" / "dashboard.yaml")
    dep = next(d for d in docs if d["kind"] == "Deployment")
    service = next(d for d in docs if d["kind"] == "Service")
    [c] = dep["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e["value"] for e in c["env"]}
    assert env["DASHBOARD_PROMETHEUS_URL"] == svc["environment"]["DASHBOARD_PROMETHEUS_URL"]
    assert env["DASHBOARD_PROMETHEUS_URL"] == dash.DEFAULT_PROMETHEUS_URL
    assert c["ports"][0]["containerPort"] == service["spec"]["ports"][0]["port"]
    assert service["spec"]["ports"][0]["port"] == dash.DEFAULT_PORT
    # Not DASHBOARD_PORT: that is the name a Service link would inject.
    assert "DASHBOARD_PORT" not in env and "DASHBOARD_PORT" not in svc["environment"]
    kust = (ROOT / "deploy" / "k8s" / "monitoring" / "kustomization.yaml").read_text()
    assert "- dashboard.yaml" in kust


def test_image_builds_the_frontend_without_node_in_the_final_stage():
    dockerfile = (ROOT / "Dockerfile").read_text()
    stages = dockerfile.split("\nFROM ")
    final = stages[-1]
    assert final.startswith("python:"), "the final image is the Python one"
    assert "node" not in final.lower().replace("pulsewatch", "")
    assert "COPY --from=frontend /build/src/pulsewatch/web ./src/pulsewatch/web" in dockerfile
    assert "RUN npm ci" in dockerfile and "npm install" not in dockerfile
    assert "AS frontend-check" in dockerfile
    dockerignore = (ROOT / ".dockerignore").read_text().splitlines()
    assert {"frontend/node_modules", "src/pulsewatch/web"} <= set(dockerignore)


def test_npm_dependencies_are_exact_and_locked():
    pkg = json.loads((ROOT / "frontend" / "package.json").read_text())
    lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text())
    for section in ("dependencies", "devDependencies"):
        for name, version in pkg[section].items():
            assert version[0].isdigit(), f"{name} {version}: pin an exact version"
            assert lock["packages"][f"node_modules/{name}"]["version"] == version, name
    npmrc = (ROOT / "frontend" / ".npmrc").read_text()
    assert "save-exact=true" in npmrc and "ignore-scripts=true" in npmrc


def test_ci_and_dependabot_cover_the_frontend():
    [ci] = _yaml(ROOT / ".github" / "workflows" / "ci.yml")
    steps = " ".join(s.get("run", "") for s in ci["jobs"]["frontend"]["steps"])
    assert "docker build --target frontend-check" in steps
    assert "frontend" in ci["jobs"]["release"]["needs"]
    [dependabot] = _yaml(ROOT / ".github" / "dependabot.yml")
    npm = [u for u in dependabot["updates"] if u["package-ecosystem"] == "npm"]
    assert [u["directory"] for u in npm] == ["/frontend"]
    scripts = json.loads((ROOT / "frontend" / "package.json").read_text())["scripts"]
    assert scripts["check"] == "npm run lint && npm run typecheck && npm test"
    assert "npm run lint && npm run typecheck && npm test" in (ROOT / "Dockerfile").read_text()


def test_favicon_is_the_brand_one():
    brand = (ROOT / "docs" / "brand" / "favicon.svg").read_bytes()
    assert brand == dash._FAVICON


# --- the details panel (D-006 step 2) -------------------------------------------------------

EU = {"target": "example", "region": "eu-sim"}
US = {"target": "example", "region": "us-sim"}


def detail_responses(
    range_: str = "24h", name: str = "example"
) -> dict[str, dict | httpx.Response]:
    def q(template: str) -> str:
        return dash.range_query(template, name, range_)

    return {
        f'pulsewatch_up{{target="{name}"}}': vector(
            (EU, "1"), (US, "0"), ({**EU, "target": "other"}, "1")
        ),
        q(dash.Q_RANGE_UPTIME): vector((EU, "0.9986111"), (US, "0.5")),
        q(dash.Q_RANGE_LATENCY): vector((EU, "0.1204"), (US, "NaN")),
        q(dash.Q_RANGE_P95): vector((EU, "0.41")),
        q(dash.Q_RANGE_CHECKS): vector((EU, "1440.4"), (US, "1439.6")),
        q(dash.Q_RANGE_FAILED): vector((EU, "2"), (US, "720")),
        q(dash.Q_LAST_ERROR): vector(
            ({**US, "error": "old reason"}, "1798290000"),
            ({**US, "error": "ConnectError: Connection refused"}, "1798293600"),
            ({**US, "error": "older reason"}, "1798280000"),
            ({**EU, "error": "unexpected status 503"}, "1798200000"),
            (US, "1798299999"),  # no error label: skipped
        ),
    }


def test_label_matcher_escapes_values():
    assert dash.label_matcher(target="a") == '{target="a"}'
    assert dash.label_matcher(target='a"b\\c\nd', result="down") == (
        '{target="a\\"b\\\\c\\nd", result="down"}'
    )
    assert dash.range_query(dash.Q_RANGE_FAILED, "x", "1h") == (
        'sum by (target, region) (increase(pulsewatch_probes_total{target="x", result="down"}[1h]))'
    )


def test_links():
    assert dash.grafana_link(None, "a", "1h") is None
    assert dash.grafana_link("http://g:3000/", "a b", "7d") == (
        "http://g:3000/d/pulsewatch-overview/?var-target=a+b&from=now-7d&to=now"
    )
    assert dash.api_link("", "a") is None
    assert dash.api_link("http://localhost:8000/", "a/b") == (
        "http://localhost:8000/targets/a%2Fb/results"
    )


async def test_details_reads_every_query():
    prom = dash.Prometheus("http://prom:9090", fake_prometheus(detail_responses()))
    snap = await prom.details("example", "24h")
    assert snap is not None
    assert snap.regions == ["eu-sim", "us-sim"]
    assert snap.latency_s == {"eu-sim": 0.1204, "us-sim": None}
    assert snap.last_error["us-sim"].message == "ConnectError: Connection refused"
    assert snap.last_error["us-sim"].at == datetime.fromtimestamp(1798293600, UTC)
    assert snap.last_error["eu-sim"].message == "unexpected status 503"


async def test_details_unknown_target():
    responses: dict[str, dict | httpx.Response] = {'pulsewatch_up{target="nope"}': vector()}
    prom = dash.Prometheus("http://prom:9090", fake_prometheus(responses))
    assert await prom.details("nope", "1h") is None


def test_build_details():
    snap = dash.RangeSnapshot(
        regions=["eu-sim", "us-sim"],
        uptime={"eu-sim": 0.9986111, "us-sim": None},
        latency_s={"eu-sim": 0.1204},
        checks={"eu-sim": 1440.4},
        failed={"eu-sim": 2.0},
    )
    d = dash.build_details("example", "1h", snap, NOW, "http://g:3000", "http://a:8000")
    eu, us = d.regions
    assert (eu.uptime_percent, eu.latency_ms, eu.p95_ms, eu.checks, eu.failed) == (
        99.861,
        120.4,
        None,
        1440,
        2,
    )
    assert (us.uptime_percent, us.checks, us.last_error) == (None, None, None)
    assert d.range_seconds == 3600
    assert (
        d.grafana_url
        == "http://g:3000/d/pulsewatch-overview/?var-target=example&from=now-1h&to=now"
    )
    assert d.api_url == "http://a:8000/targets/example/results"


def details_client(responses, web_dir: Path) -> TestClient:
    return TestClient(
        create_app("http://prom:9090", fake_prometheus(responses), web_dir, clock=lambda: NOW)
    )


def test_details_endpoint(web):
    with details_client(detail_responses("7d"), web) as c:
        r = c.get("/api/targets/example?range=7d")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "example" and body["range"] == "7d" and body["range_seconds"] == 604800
    assert body["generated_at"] == "2026-12-26T15:00:00+00:00"
    eu, us = body["regions"]
    assert eu == {
        "region": "eu-sim",
        "uptime_percent": 99.861,
        "latency_ms": 120.4,
        "p95_ms": 410.0,
        "checks": 1440,
        "failed": 2,
        "last_error": {"message": "unexpected status 503", "at": "2026-12-25T12:00:00+00:00"},
    }
    assert us["latency_ms"] is None and us["failed"] == 720
    assert us["last_error"]["message"] == "ConnectError: Connection refused"
    assert body["grafana_url"].endswith("var-target=example&from=now-7d&to=now")
    assert body["api_url"] == "http://localhost:8000/targets/example/results"
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_details_defaults_to_24h(web):
    with details_client(detail_responses("24h"), web) as c:
        assert c.get("/api/targets/example").json()["range"] == "24h"


def test_details_404_and_bad_range(web):
    responses: dict[str, dict | httpx.Response] = {'pulsewatch_up{target="nope"}': vector()}
    with details_client(responses, web) as c:
        missing = c.get("/api/targets/nope")
        bad = c.get("/api/targets/nope?range=30d")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "no region reports target 'nope'"
    assert bad.status_code == 422


def test_details_503_when_prometheus_fails(web, caplog):
    responses = {'pulsewatch_up{target="example"}': httpx.Response(503, text="down")}
    with details_client(responses, web) as c, caplog.at_level("WARNING", "pulsewatch.dashboard"):
        r = c.get("/api/targets/example")
    assert r.status_code == 503
    assert r.json()["detail"].startswith("Prometheus is unreachable: ")


@pytest.mark.parametrize(
    ("env", "expected"),
    [(None, "http://localhost:8000"), ("http://api.lan:8000", "http://api.lan:8000"), ("", None)],
)
def test_run_reads_the_api_link(monkeypatch, env, expected):
    if env is None:
        monkeypatch.delenv("DASHBOARD_API_URL", raising=False)
    else:
        monkeypatch.setenv("DASHBOARD_API_URL", env)
    seen: dict = {}
    monkeypatch.setattr(dash, "create_app", lambda url, **kw: seen.update(a=kw["api_url"]))
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    dash.run()
    assert seen["a"] == expected


# --- the alert inbox (D-006 step 3) -----------------------------------------------------------

AM_ALERTS = [
    {
        "fingerprint": "a1",
        "labels": {"alertname": "TargetDown", "severity": "page", "target": "blackhole"},
        "annotations": {"summary": "blackhole is down from every region"},
        "status": {"state": "active", "inhibitedBy": [], "silencedBy": []},
    },
    {
        "fingerprint": "b2",
        "labels": {
            "alertname": "TargetSlow",
            "severity": "warn",
            "target": "blackhole",
            "region": "eu-sim",
        },
        "annotations": {"summary": "blackhole p95 is 3s from eu-sim"},
        "status": {"state": "suppressed", "inhibitedBy": ["a1"], "silencedBy": []},
    },
    {
        "fingerprint": "c3",
        "labels": {"alertname": "ProbeRegionMissing", "severity": "warn", "region": "us-sim"},
        "annotations": {},
        "status": {"state": "suppressed", "inhibitedBy": ["a1", "zz"], "silencedBy": []},
    },
    {
        "fingerprint": "d4",
        "labels": {"alertname": "TargetSlow", "severity": "warn", "target": "api"},
        "annotations": {"summary": "s"},
        "status": {"state": "suppressed", "inhibitedBy": [], "silencedBy": ["s1"]},
    },
    {
        "fingerprint": "e5",
        "labels": {"alertname": "Odd", "severity": "page"},
        "status": {"state": "suppressed", "inhibitedBy": ["gone"], "silencedBy": []},
    },
    {
        "fingerprint": "w",
        "labels": {"alertname": "Watchdog", "severity": "none"},
        "status": {"state": "suppressed", "inhibitedBy": [], "silencedBy": ["s2"]},
    },
    "not an alert",
]
SINK_NOTES = [
    {
        "received_at": f"2026-12-26T14:{m:02d}:00+00:00",
        "receiver": "page",
        "payload": {"alerts": [{**AM_ALERTS[0], "status": "firing"}]},  # type: ignore[dict-item]
    }
    for m in range(60)
]
SINK_HEARTBEAT = {"state": "ok", "reason": "last heartbeat 12s ago", "last_seen": "x"}


def test_held_back_names_the_reason():
    held = dash.held_back(AM_ALERTS)  # type: ignore[arg-type]
    assert [(h.name, h.severity, h.target, h.by, h.reason) for h in held] == [
        ("Odd", "page", None, [], "Not sent: held back by an inhibition rule."),
        ("ProbeRegionMissing", "warn", None, ["TargetDown"], "Not sent: TargetDown is firing."),
        (
            "TargetSlow",
            "warn",
            "api",
            [],
            "Not sent: silenced in Alertmanager.",
        ),
        (
            "TargetSlow",
            "warn",
            "blackhole",
            ["TargetDown"],
            "Not sent: TargetDown is firing for the same target.",
        ),
    ]
    assert held[1].summary == "ProbeRegionMissing" and held[3].region == "eu-sim"


def test_held_back_by_several():
    alerts = [
        {"fingerprint": "1", "labels": {"alertname": "A"}, "status": {"state": "active"}},
        {"fingerprint": "2", "labels": {"alertname": "B"}, "status": {"state": "active"}},
        {
            "fingerprint": "3",
            "labels": {"alertname": "C", "target": "t"},
            "status": {"state": "suppressed", "inhibitedBy": ["2", "1"]},
        },
    ]
    [held] = dash.held_back(alerts)
    assert held.reason == "Not sent: A and B are firing for the same target."


def inbox_client(
    routes: Mapping[str, object], web_dir: Path, inbox_url: str | None = "http://localhost:9095"
) -> TestClient:
    return inbox_client_and_requests(routes, web_dir, inbox_url)[0]


def inbox_client_and_requests(
    routes: Mapping[str, object], web_dir: Path, inbox_url: str | None = "http://localhost:9095"
) -> tuple[TestClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        answer = routes[f"{request.url.host}{request.url.path}"]
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_app(
        "http://prom:9090",
        client,
        web_dir,
        clock=lambda: NOW,
        alertmanager_url="http://am:9093/",
        alertsink_url="http://sink:9095",
        inbox_url=inbox_url,
    )
    return TestClient(app), seen


HEALTHY_INBOX = {
    "am/api/v2/alerts": AM_ALERTS,
    "sink/notifications": SINK_NOTES,
    "sink/heartbeat": SINK_HEARTBEAT,
}


def test_alerts_endpoint(web):
    client, seen = inbox_client_and_requests(HEALTHY_INBOX, web)
    with client as c:
        r = c.get("/api/alerts")
    assert r.status_code == 200
    body = r.json()
    assert body["generated_at"] == NOW.isoformat()
    assert body["total"] == 60 and len(body["notifications"]) == dash.INBOX_LIMIT
    first = body["notifications"][0]
    assert first["received_at"] == "2026-12-26T14:59:00+00:00"
    assert (first["tag"], first["tone"], first["target"]) == ("Page", "down", "blackhole")
    assert body["heartbeat"] == {
        "state": "ok",
        "tone": "up",
        "text": "Alerting path OK: last heartbeat 12s ago.",
        "last_seen": "x",
    }
    assert [h["name"] for h in body["held_back"]][-1] == "TargetSlow"
    assert body["inbox_url"] == "http://localhost:9095"
    assert body["alertmanager_error"] is None and body["alert_sink_error"] is None
    assert all(req.headers["accept"] == "application/json" for req in seen)


def test_alerts_endpoint_survives_one_source_failing(web, caplog):
    routes = {**HEALTHY_INBOX, "am/api/v2/alerts": httpx.Response(503, text="no")}
    with inbox_client(routes, web, inbox_url=None) as c, caplog.at_level("WARNING"):
        body = c.get("/api/alerts").json()
    assert body["held_back"] == [] and body["total"] == 60
    assert body["alertmanager_error"].startswith("HTTPStatusError: ")
    assert body["inbox_url"] is None
    assert any("alertmanager at http://am:9093" in m for m in caplog.messages)

    routes = {**HEALTHY_INBOX, "sink/heartbeat": httpx.Response(200, text="not json")}
    with inbox_client(routes, web) as c, caplog.at_level("WARNING"):
        body = c.get("/api/alerts").json()
    assert body["heartbeat"] is None and body["notifications"] == [] and body["total"] == 0
    assert body["alert_sink_error"].startswith("JSONDecodeError") and body["held_back"]
    assert any("alert sink at http://sink:9095" in m for m in caplog.messages)


def test_alerts_endpoint_with_odd_shapes(web):
    routes = {"am/api/v2/alerts": {"not": "a list"}, "sink/notifications": {}, "sink/heartbeat": []}
    with inbox_client(routes, web) as c:
        body = c.get("/api/alerts").json()
    assert body["held_back"] == [] and body["notifications"] == []
    assert body["heartbeat"]["state"] == "missing"


def test_run_reads_the_inbox_addresses(monkeypatch):
    monkeypatch.setenv("DASHBOARD_ALERTMANAGER_URL", "http://am:1")
    monkeypatch.setenv("DASHBOARD_ALERTSINK_URL", "http://sink:2")
    monkeypatch.setenv("DASHBOARD_INBOX_URL", "")
    seen: dict = {}
    monkeypatch.setattr(dash, "create_app", lambda url, **kw: seen.update(kw))
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    dash.run()
    assert (seen["alertmanager_url"], seen["alertsink_url"], seen["inbox_url"]) == (
        "http://am:1",
        "http://sink:2",
        None,
    )
    for name in ("DASHBOARD_ALERTMANAGER_URL", "DASHBOARD_ALERTSINK_URL", "DASHBOARD_INBOX_URL"):
        monkeypatch.delenv(name)
    dash.run()
    assert (seen["alertmanager_url"], seen["alertsink_url"], seen["inbox_url"]) == (
        dash.DEFAULT_ALERTMANAGER_URL,
        dash.DEFAULT_ALERTSINK_URL,
        dash.DEFAULT_INBOX_URL,
    )

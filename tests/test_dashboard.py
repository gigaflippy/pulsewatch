"""The dashboard service: colour rules, Prometheus reading, and the HTTP app."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pulsewatch.dashboard as dash
from pulsewatch.dashboard import (
    HISTORY_STEP,
    LOOKBACK,
    Q_LATENCY,
    Q_SLOW,
    Q_UP,
    RegionStatus,
    Snapshot,
    build_status,
    classify,
    create_app,
    run_start,
    target_since,
)

NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
T0 = (NOW - LOOKBACK).timestamp()
STEP = HISTORY_STEP.total_seconds()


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
        answer = responses[request.url.params["query"]]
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
    }


def instant_and_range(responses: dict[str, dict | httpx.Response]) -> httpx.AsyncClient:
    """Q_UP is asked twice: as an instant vector and as a range; answer each in kind."""
    matrix = responses[Q_UP]

    def handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params["query"]
        if q == Q_UP and request.url.path == "/api/v1/query":
            assert isinstance(matrix, dict)
            rows = [(s["metric"], s["values"][-1][1]) for s in matrix["data"]["result"]]
            return httpx.Response(200, json=vector(*rows))
        answer = responses[q]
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

    prom = dash.Prometheus("http://prom:9090", httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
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
    captured = {}

    def fake_run(app, host, port, log_level):
        captured.update(app=app, host=host, port=port)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    dash.run()
    assert captured["app"].title == "Pulsewatch dashboard"
    assert (captured["host"], captured["port"]) == ("127.0.0.1", 8123)


def test_entry_point_is_declared():
    pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
    assert 'pulsewatch-dashboard = "pulsewatch.dashboard:run"' in pyproject
    assert '"src/pulsewatch/web/**"' in pyproject

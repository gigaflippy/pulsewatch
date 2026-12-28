from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pulsewatch.api import create_app
from pulsewatch.config import Settings
from pulsewatch.probe import ProbeResult


@pytest.fixture
def client(tmp_path, targets, mock_client):
    settings = Settings(db_path=tmp_path / "api.db", region="eu-test", scheduler_enabled=False)
    app = create_app(settings, targets=targets, client=mock_client)
    with TestClient(app) as c:
        yield c


def test_healthz(client):
    assert client.get("/healthz").json()["status"] == "ok"


def test_targets(client):
    names = [t["name"] for t in client.get("/targets").json()]
    assert names == ["good", "bad", "slow"]


def test_check_then_status_and_results(client):
    assert client.post("/targets/good/check").json()["up"] is True
    assert client.post("/targets/bad/check").json()["up"] is False

    status = {s["target"]: s for s in client.get("/status").json()}
    assert status["good"]["uptime_percent"] == 100.0
    assert status["bad"]["uptime_percent"] == 0.0
    assert status["slow"]["checks"] == 0

    results = client.get("/targets/good/results").json()
    assert len(results) == 1 and results[0]["region"] == "eu-test"


def test_unknown_target_404(client):
    assert client.get("/targets/nope/results").status_code == 404
    assert client.post("/targets/nope/check").status_code == 404


def test_metrics_exposed(client):
    client.post("/targets/good/check")
    client.post("/targets/slow/check")
    body = client.get("/metrics").text
    assert 'pulsewatch_up{region="eu-test",target="good"} 1.0' in body
    assert 'pulsewatch_up{region="eu-test",target="slow"} 0.0' in body
    assert 'pulsewatch_probes_total{region="eu-test",result="down",target="slow"} 1.0' in body
    assert "pulsewatch_probe_latency_seconds_bucket" in body


def test_metrics_before_any_probe(client):
    """Objectives are exported and counters start at zero, so the SLO rules have data."""
    body = client.get("/metrics").text
    for name in ("good", "bad", "slow"):
        assert f'pulsewatch_slo_objective{{region="eu-test",target="{name}"}} 0.995' in body
        for result in ("up", "down"):
            line = f'pulsewatch_probes_total{{region="eu-test",result="{result}",target="{name}"}}'
            assert f"{line} 0.0" in body
    # The up gauge stays absent until a probe has run: no fake "down" before the first check.
    assert "pulsewatch_up{" not in body


def test_status_window_validation(client):
    assert client.get("/status?window=10").status_code == 422


def test_create_app_loads_targets_file_and_starts_scheduler(tmp_path, mock_client):
    targets_file = tmp_path / "targets.yaml"
    targets_file.write_text("targets:\n  - name: good\n    url: https://good.test\n")
    settings = Settings(db_path=tmp_path / "api.db", targets_file=targets_file, region="eu-test")
    app = create_app(settings, client=mock_client)  # scheduler_enabled defaults to true
    with TestClient(app) as c:
        assert [t["name"] for t in c.get("/targets").json()] == ["good"]


def test_response_json_shape_unchanged(client):
    """The response models only document the API: field names and formats stay as before."""
    result = client.post("/targets/good/check").json()
    assert set(result) == {
        "target",
        "region",
        "timestamp",
        "up",
        "status_code",
        "latency_ms",
        "error",
    }
    # Same "+00:00" offset form as the old dict-based responses, not pydantic's "Z".
    assert result["timestamp"].endswith("+00:00")
    assert client.get("/targets/good/results").json()[0] == result

    status = {s["target"]: s for s in client.get("/status").json()}
    assert set(status["good"]) == {
        "target",
        "window_seconds",
        "checks",
        "uptime_percent",
        "latency_p50_ms",
        "latency_p95_ms",
        "last",
    }
    assert status["good"]["last"] == result
    assert status["slow"]["last"] is None

    target = client.get("/targets").json()[0]
    assert target["url"] == "https://good.test/" and target["expected_status"] == [200]
    assert set(client.get("/healthz").json()) == {"status", "region", "version"}


def test_unknown_target_404_body(client):
    resp = client.post("/targets/banana/check")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "unknown target 'banana'"}


def _ref(schema):
    return schema["$ref"].rsplit("/", 1)[-1]


def test_openapi_documents_response_schemas(client):
    """Issue #50: /docs showed {"additionalProp1": {}} and no 404."""
    spec = client.get("/openapi.json").json()
    paths, schemas = spec["paths"], spec["components"]["schemas"]

    def ok_schema(path, method="get"):
        return paths[path][method]["responses"]["200"]["content"]["application/json"]["schema"]

    assert _ref(ok_schema("/healthz")) == "Health"
    assert _ref(ok_schema("/targets")["items"]) == "Target"
    assert _ref(ok_schema("/status")["items"]) == "TargetStatus"
    assert _ref(ok_schema("/targets/{name}/results")["items"]) == "ProbeResultOut"
    assert _ref(ok_schema("/targets/{name}/check", "post")) == "ProbeResultOut"

    for path, method in (("/targets/{name}/results", "get"), ("/targets/{name}/check", "post")):
        not_found = paths[path][method]["responses"]["404"]
        assert _ref(not_found["content"]["application/json"]["schema"]) == "ErrorDetail"

    result = schemas["ProbeResultOut"]["properties"]
    assert result["timestamp"]["format"] == "date-time"
    assert {"up", "status_code", "latency_ms", "error"} <= set(result)
    assert "last" in schemas["TargetStatus"]["properties"]
    assert "url" in schemas["Target"]["properties"]
    # No endpoint is left as a free-form object any more.
    assert "additionalProperties" not in str(
        [ok_schema(p, m) for p, m in (("/healthz", "get"), ("/status", "get"))]
    )


def test_docs_pages_carry_the_pulsewatch_brand(client):
    """/docs and /redoc show the Pulsewatch favicon and tab title, not FastAPI's."""
    for path in ("/docs", "/redoc"):
        page = client.get(path)
        assert page.status_code == 200
        assert "<title>Pulsewatch API</title>" in page.text
        assert 'href="/favicon.svg"' in page.text
    icon = client.get("/favicon.svg")
    assert icon.status_code == 200
    assert icon.headers["content-type"] == "image/svg+xml"
    # The schema is unchanged and doesn't list the helper routes.
    paths = client.get("/openapi.json").json()["paths"]
    assert "/favicon.svg" not in paths and "/docs" not in paths


def test_packaged_favicon_matches_the_brand_file():
    """The copy shipped in the package is the same file as docs/brand/favicon.svg."""
    root = Path(__file__).resolve().parents[1]
    packaged = root / "src/pulsewatch/static/favicon.svg"
    assert packaged.read_bytes() == (root / "docs/brand/favicon.svg").read_bytes()


def test_numbers_are_rounded_for_people(tmp_path, targets, mock_client):
    """Latency to 0.1 ms and uptime to 3 decimals, not 14 digits of float noise."""
    settings = Settings(db_path=tmp_path / "round.db", region="eu-test", scheduler_enabled=False)
    app = create_app(settings, targets=targets, client=mock_client)
    now = datetime.now(UTC)
    storage = app.state.storage
    for i, (up, ms) in enumerate([(True, 95.31234567891234), (True, 101.27777), (False, None)]):
        storage.add(
            ProbeResult(
                target="good",
                region="eu-test",
                timestamp=now - timedelta(seconds=10 - i),
                up=up,
                status_code=200 if up else None,
                latency_ms=ms,
                error=None if up else "timeout",
            )
        )
    with TestClient(app) as c:
        good = {s["target"]: s for s in c.get("/status").json()}["good"]
        assert good["uptime_percent"] == 66.667
        assert good["latency_p50_ms"] == round(good["latency_p50_ms"], 1)
        assert good["latency_p95_ms"] == round(good["latency_p95_ms"], 1)
        latencies = [r["latency_ms"] for r in c.get("/targets/good/results").json()]
        assert latencies == [None, 101.3, 95.3]


def test_last_error_metric(client):
    """A failed probe exports why it failed; a success leaves the last error in place."""
    client.post("/targets/bad/check")
    client.post("/targets/good/check")
    body = client.get("/metrics").text
    lines = [line for line in body.splitlines() if line.startswith("pulsewatch_last_error")]
    assert len(lines) == 1
    assert lines[0].startswith(
        'pulsewatch_last_error_timestamp_seconds{error="unexpected status 503",'
        'region="eu-test",target="bad"}'
    )

from datetime import UTC, datetime

from pulsewatch.metrics import MAX_ERROR_LABEL, Metrics
from pulsewatch.probe import ProbeResult


def _down(error: str | None, second: int) -> ProbeResult:
    ts = datetime(2026, 12, 27, 3, 0, second, tzinfo=UTC)
    return ProbeResult("t", "eu", ts, False, None, None, error)


def _errors(m: Metrics) -> dict[str, float]:
    out = {}
    for metric in m.last_error.collect():
        for s in metric.samples:
            out[s.labels["error"]] = s.value
    return out


def test_last_error_keeps_one_series_per_target_and_region():
    m = Metrics()
    m.observe(_down("ConnectError: Connection refused", 1))
    m.observe(_down("ConnectError: Connection refused", 2))
    assert _errors(m) == {"ConnectError: Connection refused": _down(None, 2).timestamp.timestamp()}
    m.observe(_down("unexpected status 503", 3))
    assert list(_errors(m)) == ["unexpected status 503"]


def test_last_error_without_a_reason_and_a_long_reason():
    m = Metrics()
    m.observe(_down(None, 1))
    assert list(_errors(m)) == ["down"]
    m.observe(_down("x" * 1000, 2))
    assert list(_errors(m)) == ["x" * MAX_ERROR_LABEL]

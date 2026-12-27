"""Chaos experiments: the checker script, and its wiring into the Makefile and CI.

The experiments themselves run on kind in the CI `chaos` job; these tests keep the job
honest (every alert it waits for exists, with the severity it expects to be routed by)
and cover scripts/chaos_check.py against a fake Prometheus / Alertmanager / alert sink.
"""

from __future__ import annotations

import json
import re
import shlex
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from tests.helpers import load_script

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "chaos_check.py"
CI = ROOT / ".github" / "workflows" / "ci.yml"
RULES = ROOT / "deploy" / "prometheus" / "rules.yml"
MAKEFILE = ROOT / "Makefile"
ALERTMANAGER = ROOT / "deploy" / "alertmanager" / "alertmanager.yml"

cc = load_script("chaos_check")


def _alerts() -> dict[str, dict]:
    groups = yaml.safe_load(RULES.read_text())["groups"]
    return {r["alert"]: r for g in groups for r in g["rules"] if "alert" in r}


def _chaos_commands() -> list[list[str]]:
    """Every `$CHECK ...` invocation in the CI chaos job, as argv lists."""
    job = yaml.safe_load(CI.read_text())["jobs"]["chaos"]
    cmds = []
    for step in job["steps"]:
        for line in step.get("run", "").splitlines():
            line = line.strip()
            if line.startswith("$CHECK "):
                argv = shlex.split(line[len("$CHECK ") :])
                if argv[0] == "--timeout":
                    argv = argv[2:]
                cmds.append(argv)
    return cmds


# --- pure helpers ---------------------------------------------------------------------


def test_parse_labels():
    assert cc.parse_labels(["target=api", "region=eu-sim"]) == {"target": "api", "region": "eu-sim"}
    assert cc.parse_labels(["summary=a=b"]) == {"summary": "a=b"}
    with pytest.raises(ValueError):
        cc.parse_labels(["no-equals"])
    with pytest.raises(ValueError):
        cc.parse_labels(["1bad=x"])


def test_selector_quotes_values_and_adds_firing_state():
    assert (
        cc.selector("TargetDown", {"target": 'we"ird'})
        == 'ALERTS{alertname="TargetDown", alertstate="firing", target="we\\"ird"}'
    )
    assert cc.selector("ProbeAgentsAbsent", {}, firing=False) == (
        'ALERTS{alertname="ProbeAgentsAbsent"}'
    )


def test_never_fired_query_validates_window():
    q = cc.never_fired_query("TargetDown", {"target": "example"}, "15m")
    assert q.startswith("max_over_time(ALERTS{") and q.endswith("}[15m])")
    with pytest.raises(ValueError):
        cc.never_fired_query("TargetDown", {}, "15m] or vector(1")


def _notification(receiver, status, **labels):
    return {"receiver": receiver, "payload": {"alerts": [{"status": status, "labels": labels}]}}


def test_delivered_filters_receiver_status_and_labels():
    inbox = [
        _notification("warn", "firing", alertname="ProbeRegionMissing", region="us-sim"),
        _notification("warn", "resolved", alertname="ProbeRegionMissing", region="eu-sim"),
        _notification("page", "firing", alertname="ProbeAgentsAbsent"),
    ]
    assert cc.delivered(inbox, "warn", "ProbeRegionMissing", {"region": "us-sim"})
    assert not cc.delivered(inbox, "warn", "ProbeRegionMissing", {"region": "eu-sim"})
    assert cc.delivered(inbox, "warn", "ProbeRegionMissing", {"region": "eu-sim"}, "resolved")
    assert not cc.delivered(inbox, "page", "ProbeRegionMissing", {})
    assert cc.delivered(inbox, "page", "ProbeAgentsAbsent", {})


def test_inhibited_needs_every_matching_alert_suppressed_by_something():
    def am(state, inhibited_by, **labels):
        return {"labels": labels, "status": {"state": state, "inhibitedBy": inhibited_by}}

    want = {"region": "eu-sim"}
    assert not cc.inhibited([], "ProbeRegionMissing", want)  # absent is not inhibited
    held = am("suppressed", ["fp1"], alertname="ProbeRegionMissing", region="eu-sim")
    assert cc.inhibited([held], "ProbeRegionMissing", want)
    # silenced, not inhibited
    silenced = am("suppressed", [], alertname="ProbeRegionMissing", region="eu-sim")
    assert not cc.inhibited([silenced], "ProbeRegionMissing", want)
    active = am("active", [], alertname="ProbeRegionMissing", region="eu-sim")
    assert not cc.inhibited([held, active], "ProbeRegionMissing", want)


# --- the CLI against fake services -----------------------------------------------------


class FakeServices:
    """One HTTP server playing Prometheus, Alertmanager and the alert sink."""

    def __init__(self):
        self.series: dict[str, list] = {}  # PromQL string -> result list
        self.queries: list[str] = []
        self.times: list[str | None] = []  # the ?time= of each query, None for "now"
        self.start_time = "2023-11-14T22:13:20Z"  # what /api/v1/status/runtimeinfo reports
        self.inbox: list[dict] = []
        self.am_alerts: list[dict] = []
        self.heartbeat: object = {"state": "waiting"}
        self.dashboard: object = {"targets": []}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                body: object
                if url.path == "/api/v1/query":
                    params = parse_qs(url.query)
                    q = params["query"][0]
                    fake.queries.append(q)
                    fake.times.append(params.get("time", [None])[0])
                    body = {"status": "success", "data": {"result": fake.series.get(q, [])}}
                elif url.path == "/api/v1/status/runtimeinfo":
                    body = {"status": "success", "data": {"startTime": fake.start_time}}
                elif url.path == "/notifications":
                    body = fake.inbox
                elif url.path == "/api/v2/alerts":
                    body = fake.am_alerts
                elif url.path == "/heartbeat":
                    body = fake.heartbeat
                elif url.path == "/api/status":
                    body = fake.dashboard
                else:
                    self.send_error(404)
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def fake(monkeypatch):
    f = FakeServices()
    for var in ("PROMETHEUS_URL", "SINK_URL", "ALERTMANAGER_URL", "DASHBOARD_URL"):
        monkeypatch.setenv(var, f.url)
    monkeypatch.setattr(cc.time, "sleep", lambda _: None)
    yield f
    f.server.shutdown()


def test_cli_wait_alert(fake):
    sel = cc.selector("TargetDownInSomeRegions", {"target": "example", "region": "us-sim"})
    assert (
        cc.main(
            [
                "--timeout",
                "0",
                "wait-alert",
                *["TargetDownInSomeRegions", "target=example", "region=us-sim"],
            ]
        )
        == 1
    )
    fake.series[sel] = [{"metric": {}, "value": [0, "1"]}]
    assert (
        cc.main(["wait-alert", "TargetDownInSomeRegions", "target=example", "region=us-sim"]) == 0
    )
    assert fake.queries[-1] == sel


def test_cli_not_firing_and_never_fired(fake):
    assert cc.main(["not-firing", "ProbeAgentsAbsent"]) == 0
    assert cc.main(["never-fired", "TargetDown", "target=example", "--window", "15m"]) == 0
    fake.series[cc.never_fired_query("TargetDown", {"target": "example"}, "15m")] = [
        {"metric": {}, "value": [0, "1"]}
    ]
    assert cc.main(["never-fired", "TargetDown", "target=example", "--window", "15m"]) == 1


def test_cli_delivered(fake):
    assert cc.main(["--timeout", "0", "wait-delivered", "page", "ProbeAgentsAbsent"]) == 1
    assert cc.main(["not-delivered", "page", "ProbeAgentsAbsent"]) == 0
    fake.inbox.append(_notification("page", "firing", alertname="ProbeAgentsAbsent"))
    assert cc.main(["wait-delivered", "page", "ProbeAgentsAbsent"]) == 0
    assert cc.main(["not-delivered", "page", "ProbeAgentsAbsent"]) == 1


def test_cli_wait_value_needs_exactly_one_matching_sample(fake):
    q = "count(count by (region) (pulsewatch_up))"
    fake.series[q] = [{"metric": {}, "value": [0, "1"]}]
    assert cc.main(["--timeout", "0", "wait-value", q, "2"]) == 1
    fake.series[q] = [{"metric": {}, "value": [0, "2"]}]
    assert cc.main(["wait-value", q, "2"]) == 0


def test_cli_wait_inhibited(fake):
    assert cc.main(["--timeout", "0", "wait-inhibited", "ProbeRegionMissing"]) == 1
    fake.am_alerts.append(
        {
            "labels": {"alertname": "ProbeRegionMissing", "region": "eu-sim"},
            "status": {"state": "suppressed", "inhibitedBy": ["abc"]},
        }
    )
    assert cc.main(["wait-inhibited", "ProbeRegionMissing", "region=eu-sim"]) == 0


def test_cli_wait_heartbeat(fake, capsys):
    assert cc.main(["--timeout", "0", "wait-heartbeat", "missing"]) == 1
    assert "TIMEOUT" in capsys.readouterr().out
    fake.heartbeat = {"state": "missing", "reason": "no heartbeat for 61s"}
    assert cc.main(["wait-heartbeat", "missing"]) == 0
    assert "no heartbeat for 61s" in capsys.readouterr().out
    fake.heartbeat = ["not", "an", "object"]  # wrong shape: retried, then a timeout
    assert cc.main(["--timeout", "0", "wait-heartbeat", "ok"]) == 1
    assert "expected an object with a state" in capsys.readouterr().err


def _card(state, **regions):
    return {
        "name": "example",
        "state": state,
        "regions": [{"region": r, "up": up} for r, up in regions.items()],
    }


def test_card_matches():
    partition = _card("degraded", **{"eu-sim": True, "us-sim": False})
    assert cc.card_matches(partition, "degraded", ["us-sim"], 2)
    assert cc.card_matches(partition, "degraded", None, None)
    assert not cc.card_matches(partition, "degraded", ["eu-sim"], None)
    assert not cc.card_matches(partition, "degraded", [], None)
    assert not cc.card_matches(partition, "degraded", None, 1)
    assert not cc.card_matches(partition, "up", None, None)
    assert not cc.card_matches(None, "up", None, None)
    assert cc.card_matches(_card("up", local=True), "up", [], 1)


def test_dashboard_card_checks_the_shape():
    assert cc.dashboard_card({"targets": [_card("up")]}, "example") == _card("up")
    assert cc.dashboard_card({"targets": []}, "example") is None
    with pytest.raises(RuntimeError, match="expected an object"):
        cc.dashboard_card(["nope"], "example")
    with pytest.raises(RuntimeError, match="dashboard targets"):
        cc.dashboard_card({"targets": "nope"}, "example")


def test_cli_wait_dashboard(fake, capsys):
    assert cc.main(["--timeout", "0", "wait-dashboard", "example", "up"]) == 1
    fake.dashboard = {"targets": [_card("degraded", **{"eu-sim": True, "us-sim": False})]}
    args = ["wait-dashboard", "example", "degraded", "--down", "us-sim", "--regions", "2"]
    assert cc.main(args) == 0
    assert "ok: dashboard example" in capsys.readouterr().out
    assert cc.main(["--timeout", "0", "wait-dashboard", "example", "degraded", "--down"]) == 1


def test_cli_keeps_waiting_through_connection_errors(monkeypatch):
    monkeypatch.setenv("PROMETHEUS_URL", "http://127.0.0.1:9")  # nothing listens here
    monkeypatch.setattr(cc.time, "sleep", lambda _: None)
    assert cc.main(["--timeout", "0", "wait-alert", "TargetDown"]) == 1


# --- wiring -------------------------------------------------------------------------------

SEVERITY_FOR_RECEIVER = {"page": "page", "warn": "warn"}


def test_ci_chaos_job_only_checks_real_alerts_on_the_right_receiver():
    alerts = _alerts()
    cmds = _chaos_commands()
    assert cmds, "chaos job has no $CHECK steps"
    for argv in cmds:
        cmd = argv[0]
        if cmd in ("wait-alert", "not-firing", "never-fired", "wait-inhibited"):
            assert argv[1] in alerts, argv
        elif cmd in ("wait-delivered", "not-delivered"):
            receiver, name = argv[1], argv[2]
            assert name in alerts, argv
            assert alerts[name]["labels"]["severity"] == SEVERITY_FOR_RECEIVER[receiver], argv
        elif cmd == "wait-dashboard":
            assert argv[2] in ("up", "degraded", "down"), argv
        else:
            assert cmd == "wait-value", argv


def test_ci_chaos_job_exercises_each_failure_mode():
    waited = {argv[1] for argv in _chaos_commands() if argv[0] == "wait-alert"}
    assert {"TargetDownInSomeRegions", "ProbeRegionMissing", "ProbeAgentsAbsent"} <= waited
    inhibited = {argv[1] for argv in _chaos_commands() if argv[0] == "wait-inhibited"}
    am = yaml.safe_load(ALERTMANAGER.read_text())
    sources = {
        rule["source_matchers"][0]: rule["target_matchers"][0] for rule in am["inhibit_rules"]
    }
    assert sources['alertname="ProbeAgentsAbsent"'] == 'alertname="ProbeRegionMissing"'
    assert inhibited == {"ProbeRegionMissing"}


def test_ci_chaos_job_checks_the_dashboard_colours():
    """The dashboard turns yellow for a partition, and green again after the heal."""
    cards = [argv[1:] for argv in _chaos_commands() if argv[0] == "wait-dashboard"]
    assert ["example", "degraded", "--down", "us-sim", "--regions", "2"] in cards
    assert ["example", "up", "--down", "--regions", "2"] in cards


def test_ci_chaos_job_uses_make_targets_that_exist():
    makefile = MAKEFILE.read_text()
    job = yaml.safe_load(CI.read_text())["jobs"]["chaos"]
    used = set()
    for step in job["steps"]:
        used |= set(re.findall(r"\bmake ([a-z0-9-]+)", step.get("run", "")))
    assert {"chaos-partition", "chaos-kill-region", "chaos-heal"} <= used
    for target in used:
        assert re.search(rf"^{target}:", makefile, re.M), target
        assert target in makefile.split(".PHONY:")[1].split("\n\n")[0], f"{target} not .PHONY"


def test_partition_patch_is_valid_json_with_the_host_variable():
    recipe = MAKEFILE.read_text().split("chaos-partition:")[1].split("\n\n")[0]
    [patch] = re.findall(r"'(\{.*\})'", recipe)
    spec = json.loads(patch.replace("$(CHAOS_HOST)", "example.com"))["spec"]["template"]["spec"]
    assert spec["hostAliases"] == [{"ip": "127.0.0.1", "hostnames": ["example.com"]}]


def test_meta_alerts_cover_lost_agents():
    alerts = _alerts()
    assert alerts["ProbeAgentsAbsent"]["labels"]["severity"] == "page"
    assert "absent(pulsewatch_up)" in alerts["ProbeAgentsAbsent"]["expr"]
    assert alerts["ProbeRegionMissing"]["labels"]["severity"] == "warn"
    assert "by (region)" in alerts["ProbeRegionMissing"]["expr"]


def test_history_helpers():
    assert cc.history_query("pulsewatch:slo_error_ratio:5m", "10m") == (
        "count_over_time(pulsewatch:slo_error_ratio:5m[10m])"
    )
    with pytest.raises(ValueError):
        cc.history_query("up", "10 minutes")
    result = [
        {"metric": {"target": "api", "region": "eu"}, "value": [1700000000.0, "12"]},
        {"metric": {"region": "us", "target": "api"}, "value": [1700000000.0, "3"]},
    ]
    got = cc.counts(result)
    assert got == {'{region="eu",target="api"}': 12, '{region="us",target="api"}': 3}
    assert cc.history_missing(got, got) == []
    assert cc.history_missing(got, {**got, '{region="eu",target="api"}': 13}) == []
    # emptyDir after a restart: the old samples are simply gone.
    assert cc.history_missing(got, {}) == [
        '{region="eu",target="api"}: had 12 samples, now 0',
        '{region="us",target="api"}: had 3 samples, now 0',
    ]


def test_cli_history_survives_restart_or_not(fake, tmp_path, capsys):
    q = "count_over_time(pulsewatch:slo_error_ratio:5m[10m])"
    snap = tmp_path / "slo.json"
    series: list[dict[str, Any]] = [{"metric": {"target": "example"}, "value": [1700000123.5, "2"]}]
    fake.series[q] = series
    # Too few samples yet: history-save keeps waiting and times out.
    assert (
        cc.main(["--timeout", "0", "history-save", "pulsewatch:slo_error_ratio:5m", str(snap)]) == 1
    )
    series[0]["value"][1] = "40"
    assert (
        cc.main(["--timeout", "0", "history-save", "pulsewatch:slo_error_ratio:5m", str(snap)]) == 0
    )
    saved = json.loads(snap.read_text())
    assert saved == {"query": q, "time": 1700000123.5, "counts": {'{target="example"}': 40}}

    # Still the old Prometheus (it started before the save): no verdict on the history.
    capsys.readouterr()
    assert cc.main(["--timeout", "0", "history-check", str(snap)]) == 1
    assert "NOT RESTARTED" in capsys.readouterr().out
    fake.start_time = "2023-11-14T22:17:00.123456789+00:00"  # restarted after the save

    # Prometheus restarted on an emptyDir: nothing at the saved moment.
    fake.series[q] = []
    assert cc.main(["--timeout", "0", "history-check", str(snap)]) == 1
    assert "LOST history at t=1700000124" in capsys.readouterr().out
    assert fake.times[-1] == "1700000123.500"  # asked about the saved moment, not "now"

    # Restarted on the PVC: same answer for the same moment.
    fake.series[q] = [{"metric": {"target": "example"}, "value": [1700000123.5, "40"]}]
    assert cc.main(["--timeout", "0", "history-check", str(snap)]) == 0
    assert "kept: all 1 series" in capsys.readouterr().out


def test_parse_go_time():
    assert cc.parse_go_time("2023-11-14T22:13:20Z") == 1700000000
    assert cc.parse_go_time("2023-11-14T23:13:20.5+01:00") == 1700000000.5
    # Go writes nanoseconds; datetime alone only takes microseconds.
    assert abs(cc.parse_go_time("2023-11-14T22:13:20.123456789Z") - 1700000000.123456789) < 1e-6
    with pytest.raises(ValueError):
        cc.parse_go_time("yesterday")


def test_query_and_sink_check_the_response_shape(monkeypatch):
    ok = [{"metric": {}, "value": [0, "1"]}]
    responses = {
        "http://p/api/v1/query?query=good": {"status": "success", "data": {"result": ok}},
        "http://p/api/v1/query?query=bad": {"status": "success", "data": {"result": "oops"}},
        "http://good-sink/notifications": [{"receiver": "page"}],
        "http://bad-sink/notifications": {"error": "nope"},
    }
    monkeypatch.setattr(cc, "_get_json", lambda url: responses[url])
    assert cc.query("http://p", "good") == ok
    with pytest.raises(RuntimeError, match="expected a JSON list of objects"):
        cc.query("http://p", "bad")
    assert cc.sink("http://good-sink") == [{"receiver": "page"}]
    with pytest.raises(RuntimeError, match="bad-sink/notifications"):
        cc.sink("http://bad-sink")

#!/usr/bin/env python3
"""Assertions for the chaos experiments (`make chaos-*`, CI job `chaos`).

Asks Prometheus which alerts fire and the local alert sink which notifications arrived,
so a chaos run can check "this alert fired, was routed here, and that one never fired".
Standard library only: runs on a bare CI runner or a laptop next to `make k8s-forward`.

    chaos_check.py wait-alert TargetDownInSomeRegions target=example region=us-sim
    chaos_check.py wait-delivered warn TargetDownInSomeRegions target=example
    chaos_check.py never-fired TargetDown target=example --window 15m
    chaos_check.py not-firing ProbeAgentsAbsent
    chaos_check.py not-delivered warn ProbeRegionMissing region=eu-sim
    chaos_check.py wait-value 'count(count by (region) (pulsewatch_up))' 2
    chaos_check.py wait-inhibited ProbeRegionMissing region=eu-sim
    chaos_check.py history-save 'pulsewatch:slo_error_ratio:5m' /tmp/slo.json
    chaos_check.py history-check /tmp/slo.json      # after restarting Prometheus
    chaos_check.py wait-heartbeat missing           # the sink's dead man's switch tripped
    chaos_check.py wait-dashboard example degraded --down us-sim --regions 2

history-save waits until the series has a few samples, then records how many each series
has in the last --window at that moment. history-check first waits until it is talking to
a Prometheus that started after that moment (so a stale port-forward to the old pod can't
pass it), then asks the same question about the same moment and fails unless every count
is still there: with an emptyDir the TSDB is gone after a restart and the answer is empty.

wait-dashboard asks the dashboard (GET /api/status) for one target's card: its colour
(up, degraded, down), and optionally exactly which regions see it down and how many
regions report it.

PROMETHEUS_URL (default http://localhost:9090), ALERTMANAGER_URL (http://localhost:9093),
SINK_URL (http://localhost:9095) and DASHBOARD_URL (http://localhost:8090) point at the
port-forwarded services. `--timeout` goes
before the command. Exit status 0 = the check holds, 1 = it doesn't.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime
from typing import Any

LABEL_RE = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_]*)=(.*)$")
WINDOW_RE = re.compile(r"^\d+[smh]$")


def parse_labels(pairs: list[str]) -> dict[str, str]:
    """`["target=api", "region=eu"]` -> `{"target": "api", "region": "eu"}`."""
    labels = {}
    for pair in pairs:
        m = LABEL_RE.match(pair)
        if not m:
            raise ValueError(f"expected label=value, got {pair!r}")
        labels[m.group(1)] = m.group(2)
    return labels


def selector(alertname: str, labels: dict[str, str], firing: bool = True) -> str:
    """PromQL selector for one alert in the ALERTS series."""
    matchers = {"alertname": alertname, **labels}
    if firing:
        matchers["alertstate"] = "firing"
    body = ", ".join(f"{k}={json.dumps(v)}" for k, v in sorted(matchers.items()))
    return f"ALERTS{{{body}}}"


def never_fired_query(alertname: str, labels: dict[str, str], window: str) -> str:
    if not WINDOW_RE.match(window):
        raise ValueError(f"window must look like 15m, got {window!r}")
    return f"max_over_time({selector(alertname, labels)}[{window}])"


def matches(alert_labels: dict[str, str], alertname: str, want: dict[str, str]) -> bool:
    if alert_labels.get("alertname") != alertname:
        return False
    return all(alert_labels.get(k) == v for k, v in want.items())


def delivered(
    notifications: list[dict[str, Any]],
    receiver: str,
    alertname: str,
    want: dict[str, str],
    status: str = "firing",
) -> list[dict[str, Any]]:
    """Alerts in the sink's notifications that reached `receiver` with `status`."""
    return [
        a
        for n in notifications
        if n.get("receiver") == receiver
        for a in n.get("payload", {}).get("alerts", [])
        if a.get("status") == status and matches(a.get("labels", {}), alertname, want)
    ]


def inhibited(am_alerts: list[dict[str, Any]], alertname: str, want: dict[str, str]) -> bool:
    """True if Alertmanager holds the alert and every matching instance is inhibited.

    Reads the /api/v2/alerts shape: status.state is "suppressed" and status.inhibitedBy
    lists the fingerprints of the alerts doing the inhibiting.
    """
    hits = [a for a in am_alerts if matches(a.get("labels", {}), alertname, want)]
    return bool(hits) and all(
        a.get("status", {}).get("state") == "suppressed" and a["status"].get("inhibitedBy")
        for a in hits
    )


def history_query(promql: str, window: str) -> str:
    if not WINDOW_RE.match(window):
        raise ValueError(f"window must look like 10m, got {window!r}")
    return f"count_over_time({promql}[{window}])"


def series_key(metric: dict[str, str]) -> str:
    """Stable name for one series: `{region="eu",target="api"}`."""
    return "{" + ",".join(f"{k}={json.dumps(v)}" for k, v in sorted(metric.items())) + "}"


def counts(result: list[dict[str, Any]]) -> dict[str, int]:
    """Sample count per series from a count_over_time instant-query result."""
    return {series_key(r["metric"]): int(float(r["value"][1])) for r in result}


def history_missing(saved: dict[str, int], now: dict[str, int]) -> list[str]:
    """Series whose samples (at the saved moment) are not all there any more."""
    return [
        f"{key}: had {n} samples, now {now.get(key, 0)}"
        for key, n in sorted(saved.items())
        if now.get(key, 0) < n
    ]


def parse_go_time(value: str) -> float:
    """Unix seconds from Go's RFC 3339 (nanoseconds, `Z` or an offset), as Prometheus writes it."""
    m = re.fullmatch(r"(.+?T\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)", value)
    if not m:
        raise ValueError(f"not an RFC 3339 time: {value!r}")
    base, frac, tz = m.groups()
    stamp = datetime.fromisoformat(base + ("+00:00" if tz == "Z" else tz)).timestamp()
    return stamp + (float("0." + frac) if frac else 0.0)


def started_at(prometheus: str) -> float:
    """When the Prometheus behind this URL started (GET /api/v1/status/runtimeinfo)."""
    body = _get_json(f"{prometheus}/api/v1/status/runtimeinfo")
    if body.get("status") != "success":
        raise RuntimeError(f"runtimeinfo failed: {body}")
    return parse_go_time(body["data"]["startTime"])


def _get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=10) as resp:
        return json.load(resp)


def query(prometheus: str, promql: str, at: float | None = None) -> list[dict[str, Any]]:
    params: dict[str, str] = {"query": promql}
    if at is not None:
        params["time"] = f"{at:.3f}"
    url = f"{prometheus}/api/v1/query?" + urllib.parse.urlencode(params)
    body = _get_json(url)
    if body.get("status") != "success":
        raise RuntimeError(f"query failed: {promql}: {body}")
    return _list_of_dicts(body.get("data", {}).get("result"), f"query {promql!r}")


def sink(sink_url: str) -> list[dict[str, Any]]:
    return _list_of_dicts(_get_json(f"{sink_url}/notifications"), f"{sink_url}/notifications")


def heartbeat(sink_url: str) -> dict[str, Any]:
    """The alert sink's dead man's switch state (GET /heartbeat)."""
    body = _get_json(f"{sink_url}/heartbeat")
    if not isinstance(body, dict) or not isinstance(body.get("state"), str):
        raise RuntimeError(
            f"{sink_url}/heartbeat: expected an object with a state, got {body!r:.200}"
        )
    return body


def dashboard_card(status: Any, target: str) -> dict[str, Any] | None:
    """One target's card from the dashboard's GET /api/status, or None if it has none."""
    if not isinstance(status, dict):
        raise RuntimeError(f"dashboard: expected an object, got {status!r:.200}")
    cards = _list_of_dicts(status.get("targets"), "dashboard targets")
    return next((c for c in cards if c.get("name") == target), None)


def card_matches(
    card: dict[str, Any] | None, state: str, down: list[str] | None, regions: int | None
) -> bool:
    """`down`: the exact set of regions that see the target down (None = don't check)."""
    if card is None or card.get("state") != state:
        return False
    seen = _list_of_dicts(card.get("regions"), "dashboard regions")
    if regions is not None and len(seen) != regions:
        return False
    return down is None or {r.get("region") for r in seen if not r.get("up")} == set(down)


def _list_of_dicts(value: Any, source: str) -> list[dict[str, Any]]:
    """Checks the shape at runtime (a cast would only silence mypy), so an unexpected
    response fails here with a clear message instead of later with a KeyError."""
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise RuntimeError(f"{source}: expected a JSON list of objects, got {value!r:.200}")
    return value


def wait(check: Callable[[], bool], timeout: float, every: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if check():
                return True
        # Port-forward hiccup, empty or non-JSON body, or a failed query right after a
        # restart: keep waiting until the timeout instead of crashing the chaos job.
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"  (retrying: {exc})", file=sys.stderr)
        if time.monotonic() >= deadline:
            return False
        time.sleep(every)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--timeout", type=float, default=600, help="seconds, for wait-* commands")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("wait-alert", "not-firing"):
        s = sub.add_parser(name)
        s.add_argument("alertname")
        s.add_argument("labels", nargs="*")
    s = sub.add_parser("never-fired")
    s.add_argument("alertname")
    s.add_argument("labels", nargs="*")
    s.add_argument("--window", default="15m")
    for name in ("wait-delivered", "not-delivered"):
        s = sub.add_parser(name)
        s.add_argument("receiver")
        s.add_argument("alertname")
        s.add_argument("labels", nargs="*")
        s.add_argument("--status", default="firing", choices=["firing", "resolved"])
    s = sub.add_parser("wait-inhibited")
    s.add_argument("alertname")
    s.add_argument("labels", nargs="*")
    s = sub.add_parser("wait-value")
    s.add_argument("promql")
    s.add_argument("expected", type=float)
    s = sub.add_parser("history-save")
    s.add_argument("promql")
    s.add_argument("file")
    s.add_argument("--window", default="10m")
    s.add_argument("--min-samples", type=int, default=3)
    s = sub.add_parser("history-check")
    s.add_argument("file")
    s = sub.add_parser("wait-heartbeat")
    s.add_argument("state", choices=["ok", "missing", "waiting"])
    s = sub.add_parser("wait-dashboard")
    s.add_argument("target")
    s.add_argument("state", choices=["up", "degraded", "down"])
    s.add_argument("--down", nargs="*", metavar="REGION", help="exactly these regions down")
    s.add_argument("--regions", type=int, help="number of regions reporting the target")
    args = p.parse_args(argv)

    prom = os.environ.get("PROMETHEUS_URL", "http://localhost:9090").rstrip("/")
    sink_url = os.environ.get("SINK_URL", "http://localhost:9095").rstrip("/")
    am_url = os.environ.get("ALERTMANAGER_URL", "http://localhost:9093").rstrip("/")
    dash_url = os.environ.get("DASHBOARD_URL", "http://localhost:8090").rstrip("/")
    labels = parse_labels(getattr(args, "labels", []))

    if args.cmd == "wait-alert":
        sel = selector(args.alertname, labels)
        ok = wait(lambda: bool(query(prom, sel)), args.timeout)
        print(f"{'firing' if ok else 'NOT firing after timeout'}: {sel}")
        return 0 if ok else 1
    if args.cmd == "not-firing":
        sel = selector(args.alertname, labels)
        hits = query(prom, sel)
        print(f"{'FIRING' if hits else 'not firing'}: {sel} {hits or ''}")
        return 1 if hits else 0
    if args.cmd == "never-fired":
        q = never_fired_query(args.alertname, labels, args.window)
        hits = query(prom, q)
        print(f"{'FIRED' if hits else 'never fired'} in the last {args.window}: {q} {hits or ''}")
        return 1 if hits else 0
    if args.cmd == "wait-delivered":
        found: list[dict[str, Any]] = []

        def check() -> bool:
            found[:] = delivered(sink(sink_url), args.receiver, args.alertname, labels, args.status)
            return bool(found)

        ok = wait(check, args.timeout)
        what = f"{args.receiver} <- {args.status} {args.alertname} {labels}"
        print(f"{'delivered' if ok else 'NOT delivered after timeout'}: {what}")
        return 0 if ok else 1
    if args.cmd == "not-delivered":
        hits = delivered(sink(sink_url), args.receiver, args.alertname, labels, args.status)
        what = f"{args.receiver} <- {args.status} {args.alertname} {labels}"
        print(f"{'DELIVERED' if hits else 'not delivered'}: {what}")
        return 1 if hits else 0
    if args.cmd == "wait-inhibited":
        ok = wait(
            lambda: inhibited(_get_json(f"{am_url}/api/v2/alerts"), args.alertname, labels),
            args.timeout,
        )
        print(f"{'inhibited' if ok else 'NOT inhibited after timeout'}: {args.alertname} {labels}")
        return 0 if ok else 1
    if args.cmd == "wait-heartbeat":
        last: dict[str, Any] = {}

        def check_heartbeat() -> bool:
            last.clear()
            last.update(heartbeat(sink_url))
            return bool(last["state"] == args.state)

        ok = wait(check_heartbeat, args.timeout)
        print(f"{'ok' if ok else 'TIMEOUT'}: heartbeat {last or '?'} (want {args.state})")
        return 0 if ok else 1
    if args.cmd == "wait-dashboard":
        card: list[dict[str, Any] | None] = [None]

        def check_card() -> bool:
            card[0] = dashboard_card(_get_json(f"{dash_url}/api/status"), args.target)
            return card_matches(card[0], args.state, args.down, args.regions)

        ok = wait(check_card, args.timeout)
        want = f"{args.state} down={args.down} regions={args.regions}"
        print(f"{'ok' if ok else 'TIMEOUT'}: dashboard {args.target} = {card[0]} (want {want})")
        return 0 if ok else 1
    if args.cmd == "history-save":
        q = history_query(args.promql, args.window)
        snap: dict[str, Any] = {}

        def check_history() -> bool:
            result = query(prom, q)
            got = counts(result)
            if not got or min(got.values()) < args.min_samples:
                return False
            snap.update(query=q, time=float(result[0]["value"][0]), counts=got)
            return True

        ok = wait(check_history, args.timeout)
        if not ok:
            print(f"TIMEOUT: {q} never had {args.min_samples}+ samples per series")
            return 1
        with open(args.file, "w") as f:
            json.dump(snap, f, indent=2, sort_keys=True)
        print(f"saved {len(snap['counts'])} series at t={snap['time']:.0f}: {q} -> {args.file}")
        return 0
    if args.cmd == "history-check":
        with open(args.file) as f:
            snap = json.load(f)
        missing: list[str] = list(snap["counts"])
        restarted = wait(lambda: started_at(prom) > snap["time"], args.timeout)
        if not restarted:
            print(f"NOT RESTARTED: Prometheus at {prom} started before t={snap['time']:.0f}")
            return 1

        def check_kept() -> bool:
            missing[:] = history_missing(
                snap["counts"], counts(query(prom, snap["query"], snap["time"]))
            )
            return not missing

        ok = wait(check_kept, args.timeout)
        if ok:
            print(
                f"kept: all {len(snap['counts'])} series still have "
                f"their samples at t={snap['time']:.0f}"
            )
            return 0
        print(f"LOST history at t={snap['time']:.0f} ({snap['query']}):")
        for line in missing:
            print(f"  {line}")
        return 1
    # wait-value
    seen: list[str] = []

    def check_value() -> bool:
        result = query(prom, args.promql)
        seen[:] = [r["value"][1] for r in result]
        return len(result) == 1 and float(result[0]["value"][1]) == args.expected

    ok = wait(check_value, args.timeout)
    print(f"{'ok' if ok else 'TIMEOUT'}: {args.promql} = {seen} (want {args.expected:g})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

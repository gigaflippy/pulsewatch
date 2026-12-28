"""Alert cards: the words on each card, the heartbeat sentence, and the sink's page."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pulsewatch.alertcards import (
    ago,
    heartbeat_line,
    notification_cards,
    render_page,
    when,
)

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 28, 15, 0, tzinfo=UTC)


def note(receiver: str, at: str, *alerts: object) -> dict:
    return {"received_at": at, "receiver": receiver, "payload": {"alerts": list(alerts)}}


DOWN: dict[str, Any] = {
    "status": "firing",
    "labels": {"alertname": "TargetDown", "severity": "page", "target": "blackhole"},
    "annotations": {"summary": "blackhole is down from every region"},
    "startsAt": "2026-12-28T14:50:00Z",
    "endsAt": "0001-01-01T00:00:00Z",
}
SLOW: dict[str, Any] = {
    "status": "firing",
    "labels": {"alertname": "TargetSlow", "severity": "warn", "target": "api", "region": "us-sim"},
    "annotations": {"summary": "api p95 is 2.4s from us-sim"},
}
RESOLVED = {
    **DOWN,
    "status": "resolved",
    "endsAt": "2026-12-28T14:58:00Z",
}


def test_cards_newest_first_one_per_alert():
    items = [
        note("page", "2026-12-28T14:51:00+00:00", DOWN),
        note("warn", "2026-12-28T14:55:00+00:00", SLOW, {**SLOW, "labels": {**SLOW["labels"]}}),
        note("page", "2026-12-28T14:58:30+00:00", RESOLVED),
    ]
    cards = notification_cards(items)
    assert [(c["tag"], c["name"], c["tone"]) for c in cards] == [
        ("Resolved", "TargetDown", "up"),
        ("Warning", "TargetSlow", "degraded"),
        ("Warning", "TargetSlow", "degraded"),
        ("Page", "TargetDown", "down"),
    ]
    assert len({c["key"] for c in cards}) == 4
    assert cards[0]["ends_at"] == "2026-12-28T14:58:00Z"
    # Alertmanager's zero time means "not set"; a firing alert has no end.
    assert cards[3]["starts_at"] == "2026-12-28T14:50:00Z" and cards[3]["ends_at"] is None
    assert cards[1]["region"] == "us-sim" and cards[1]["receiver"] == "warn"
    assert notification_cards(items, limit=1) == cards[:1]


def test_cards_survive_odd_payloads():
    items = [
        {"receiver": "x", "payload": "not a dict"},
        {"receiver": "x", "payload": {"alerts": "nope"}},
        "not even a dict",
        note("default", "", "not an alert", {"labels": None, "annotations": None}),
        note("deadman", "t", {"labels": {"alertname": "X", "severity": "info"}, "annotations": {}}),
        note("", "t", {"labels": {}, "annotations": {"description": "only a description"}}),
    ]
    cards = notification_cards(items)  # type: ignore[arg-type]
    assert [(c["name"], c["tag"], c["tone"], c["summary"], c["receiver"]) for c in cards] == [
        ("Unnamed alert", "Info", "neutral", "only a description", "?"),
        ("X", "Info", "neutral", "X", "deadman"),
        ("Unnamed alert", "Info", "neutral", "Unnamed alert", "default"),
    ]


@pytest.mark.parametrize(
    ("status", "state", "tone", "text"),
    [
        ({"state": "ok", "reason": "last heartbeat 12s ago"}, "ok", "up", "Alerting path OK"),
        ({"state": "waiting", "reason": "x"}, "waiting", "neutral", "Waiting for the first"),
        ({"state": "missing", "reason": "no heartbeat for 400s"}, "missing", "down", "400s"),
        ({}, "missing", "down", "Heartbeat missing"),
    ],
)
def test_heartbeat_line(status, state, tone, text):
    line = heartbeat_line({**status, "last_seen": "2026-12-28T14:59:48+00:00"})
    assert (line["state"], line["tone"]) == (state, tone)
    assert text in line["text"] and line["last_seen"] == "2026-12-28T14:59:48+00:00"


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (-3, "just now"),
        (2, "just now"),
        (42, "42 s ago"),
        (180, "3 min ago"),
        (7200, "2 h ago"),
        (7500, "2 h 5 min ago"),
        (3 * 86400, "3 d ago"),
    ],
)
def test_ago(seconds, text):
    assert ago(seconds) == text


def test_when():
    assert when("2026-12-28T14:57:00Z", NOW) == "14:57:00 UTC (3 min ago)"
    assert when("2026-12-27T14:57:00", NOW).startswith("27 Dec 14:57:00 UTC (1 d ago)")
    assert when(None, NOW) == when("garbage", NOW) == "time unknown"


def test_page_shows_cards_heartbeat_and_links():
    items = [note("page", "2026-12-28T14:51:00+00:00", DOWN), note("page", "", RESOLVED)]
    page = render_page(items, {"state": "ok", "reason": "last heartbeat 3s ago"}, now=NOW)
    assert "<title>Alert inbox · Pulsewatch</title>" in page
    assert '<html lang="en">' in page and "<script" not in page
    assert 'class="heartbeat heartbeat--up" role="status"' in page
    assert "2 alerts, newest first" in page
    assert 'aria-label="Page: TargetDown. blackhole is down from every region"' in page
    assert "blackhole · to page 14:51:00 UTC (9 min ago) · started 14:50:00 UTC" in page
    assert "ended 14:58:00 UTC (2 min ago)" in page
    assert 'href="/notifications?format=json"' in page
    assert '<a href="/" aria-current="page">All</a>' in page


def test_page_escapes_and_filters():
    evil = {
        "status": "firing",
        "labels": {"alertname": "<img src=x>", "severity": "page"},
        "annotations": {"summary": '"><script>alert(1)</script>'},
    }
    page = render_page([note("page", "x", evil)], {"state": "missing"}, receiver="page", now=NOW)
    assert "<script>" not in page and "<img src=x>" not in page
    assert "&lt;script&gt;" in page and "1 alert for receiver “page”" in page
    assert 'href="/?receiver=page" aria-current="page"' in page
    assert 'href="/notifications?receiver=page&amp;format=json"' in page
    assert "Refresh" in page and 'href="/?receiver=page"' in page


def test_page_when_empty():
    page = render_page([], {"state": "waiting"})
    assert "No notifications yet." in page and "0 alerts" in page


def _colours(block: str) -> dict[str, str]:
    return {k: v.lower() for k, v in re.findall(r"--([a-z-]+):\s*(#[0-9a-fA-F]{6})", block)}


def test_sink_page_uses_the_dashboard_palette():
    """inbox.css repeats the dashboard's colours (the sink has no build step): keep them equal."""
    dash = (ROOT / "frontend/src/styles.css").read_text()
    sink = (ROOT / "src/pulsewatch/static/inbox.css").read_text()
    dash_dark = re.search(r"^:root \{(.*?)\}", dash, re.S | re.M)
    dash_light = re.search(r'^\[data-theme="light"\] \{(.*?)\}', dash, re.S | re.M)
    sink_dark, sink_light = re.findall(r":root \{(.*?)\}", sink, re.S)
    assert dash_dark and dash_light
    for mine, theirs in ((sink_dark, dash_dark.group(1)), (sink_light, dash_light.group(1))):
        mine_c, theirs_c = _colours(mine), _colours(theirs)
        assert len(mine_c) >= 12
        assert {k: theirs_c[k] for k in mine_c} == mine_c

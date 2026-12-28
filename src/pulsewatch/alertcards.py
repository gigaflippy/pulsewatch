"""Alert notifications as readable cards (D-006 step 3).

One place decides what an alert card says, so the alert sink's own page on :9095 and the
dashboard's alert inbox show the same cards in the same words:

  * notification_cards() turns the sink's inbox (Alertmanager webhook payloads) into one
    card per alert, newest first;
  * heartbeat_line() turns the sink's dead man's switch state into one sentence;
  * render_page() is the HTML the sink sends when a browser asks for it.

Standard library only, like the alert sink that imports it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from typing import Any, TypedDict
from urllib.parse import urlencode

# What the tag on a card says, by severity label; anything else shows "Info".
SEVERITY_TAG = {"page": "Page", "warn": "Warning"}
# The colour of a card: the dashboard's status colours (down = red, degraded = yellow).
SEVERITY_TONE = {"page": "down", "warn": "degraded"}


class Card(TypedDict):
    key: str
    status: str  # "firing" or "resolved"
    tone: str  # "down", "degraded", "up" (resolved) or "neutral"
    tag: str  # "Page", "Warning", "Resolved" or "Info"
    name: str
    summary: str
    target: str | None
    region: str | None
    receiver: str
    received_at: str
    starts_at: str | None
    ends_at: str | None


class HeartbeatLine(TypedDict):
    state: str  # the sink's state: "ok", "waiting" or "missing"
    tone: str
    text: str
    last_seen: str | None


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _time(value: Any) -> str | None:
    """Alertmanager's zero time ("0001-01-01T00:00:00Z") means "not set"."""
    v = _str(value)
    return None if v is None or v.startswith("0001-") else v


def card(receiver: str, received_at: str, alert: dict[str, Any], key: str) -> Card:
    raw_labels, raw_annotations = alert.get("labels"), alert.get("annotations")
    labels: dict[str, Any] = raw_labels if isinstance(raw_labels, dict) else {}
    annotations: dict[str, Any] = raw_annotations if isinstance(raw_annotations, dict) else {}
    name = _str(labels.get("alertname")) or "Unnamed alert"
    severity = _str(labels.get("severity")) or ""
    resolved = alert.get("status") == "resolved"
    return Card(
        key=key,
        status="resolved" if resolved else "firing",
        tone="up" if resolved else SEVERITY_TONE.get(severity, "neutral"),
        tag="Resolved" if resolved else SEVERITY_TAG.get(severity, "Info"),
        name=name,
        summary=_str(annotations.get("summary")) or _str(annotations.get("description")) or name,
        target=_str(labels.get("target")),
        region=_str(labels.get("region")),
        receiver=receiver,
        received_at=received_at,
        starts_at=_time(alert.get("startsAt")),
        ends_at=_time(alert.get("endsAt")) if resolved else None,
    )


def notification_cards(items: list[dict[str, Any]], limit: int | None = None) -> list[Card]:
    """The sink's inbox (oldest first, as GET /notifications lists it) as cards, newest first.

    A notification can carry several alerts (Alertmanager batches one group); each becomes
    its own card, in the order Alertmanager listed them.
    """
    cards: list[Card] = []
    for n, item in enumerate(reversed(items)):
        payload = item.get("payload") if isinstance(item, dict) else None
        alerts = payload.get("alerts") if isinstance(payload, dict) else None
        if not isinstance(alerts, list):
            continue
        receiver = _str(item.get("receiver")) or "?"
        received_at = _str(item.get("received_at")) or ""
        for i, alert in enumerate(alerts):
            if isinstance(alert, dict):
                cards.append(card(receiver, received_at, alert, f"{len(items) - n}.{i}"))
    return cards if limit is None else cards[:limit]


def heartbeat_line(status: dict[str, Any]) -> HeartbeatLine:
    """The sink's GET /heartbeat as one sentence for people."""
    state = status.get("state")
    reason = _str(status.get("reason")) or ""
    if state == "ok":
        tone, text = "up", f"Alerting path OK: {reason}."
    elif state == "waiting":
        tone, text = "neutral", "Waiting for the first heartbeat from Alertmanager."
    else:
        state, tone = "missing", "down"
        text = (
            "Heartbeat missing: Alertmanager or Prometheus may be down, so alerts may not "
            f"arrive ({reason})."
        )
    return HeartbeatLine(state=state, tone=tone, text=text, last_seen=_str(status.get("last_seen")))


# --- The sink's HTML page -------------------------------------------------------------------


def _parse(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def ago(seconds: float) -> str:
    """'just now', '42 s ago', '3 min ago', '2 h 5 min ago', '3 d ago'."""
    s = max(0, int(seconds))
    if s < 5:
        return "just now"
    if s < 60:
        return f"{s} s ago"
    m = s // 60
    if m < 60:
        return f"{m} min ago"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h {m} min ago" if m else f"{h} h ago"
    return f"{h // 24} d ago"


def when(iso: str | None, now: datetime) -> str:
    t = _parse(iso)
    if t is None:
        return "time unknown"
    t = t.astimezone(UTC)
    day = "" if t.date() == now.astimezone(UTC).date() else f"{t:%d %b} "
    return f"{day}{t:%H:%M:%S} UTC ({ago((now - t).total_seconds())})"


def _card_html(c: Card, now: datetime) -> str:
    where = " · ".join(x for x in (c["target"], c["region"]) if x)
    meta = [where] if where else []
    meta.append(f"to {c['receiver']} {when(c['received_at'], now)}")
    if c["status"] == "firing" and c["starts_at"]:
        meta.append(f"started {when(c['starts_at'], now)}")
    elif c["ends_at"]:
        meta.append(f"ended {when(c['ends_at'], now)}")
    label = f"{c['tag']}: {c['name']}. {c['summary']}"
    return (
        f'<li class="alert alert--{escape(c["tone"])}" aria-label="{escape(label)}">'
        f'<p class="alert__head"><span class="tag">{escape(c["tag"])}</span>'
        f'<span class="alert__name">{escape(c["name"])}</span></p>'
        f'<p class="alert__summary">{escape(c["summary"])}</p>'
        f'<p class="alert__meta">{escape(" · ".join(meta))}</p></li>'
    )


# Receivers in alertmanager.yml, for the filter links (heartbeats are never kept).
FILTERS = ("page", "warn", "default", "deadman")


def render_page(
    items: list[dict[str, Any]],
    heartbeat: dict[str, Any],
    receiver: str | None = None,
    now: datetime | None = None,
) -> str:
    """The alert sink's inbox as a page of cards, for people with a browser."""
    now = now or datetime.now(UTC)
    cards = notification_cards(items)
    hb = heartbeat_line(heartbeat)
    query = f"?{urlencode({'receiver': receiver})}" if receiver else ""
    raw = f"/notifications{query}{'&' if query else '?'}format=json"
    links = ['<a href="/"' + (' aria-current="page"' if not receiver else "") + ">All</a>"]
    for r in FILTERS:
        current = ' aria-current="page"' if r == receiver else ""
        links.append(f'<a href="/?{urlencode({"receiver": r})}"{current}>{escape(r)}</a>')
    scope = f" for receiver “{escape(receiver)}”" if receiver else ""
    if cards:
        body = '<ol class="alerts">' + "".join(_card_html(c, now) for c in cards) + "</ol>"
    else:
        body = (
            f'<p class="empty">No notifications{scope} yet. When an alert fires, Alertmanager '
            "delivers it here and it appears as a card.</p>"
        )
    count = f"{len(cards)} {'alert' if len(cards) == 1 else 'alerts'}{scope}, newest first"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Alert inbox · Pulsewatch</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/inbox.css">
</head>
<body>
<header class="top">
<img class="mark" src="/favicon.svg" alt="" width="32" height="32">
<h1>Alert inbox</h1>
<p class="sub">Pulsewatch alert sink · every notification Alertmanager delivered</p>
</header>
<main>
<p class="heartbeat heartbeat--{escape(hb["tone"])}" role="status">
<span class="dot" aria-hidden="true"></span>{escape(hb["text"])}</p>
<nav class="filters" aria-label="Receivers">{"".join(links)}</nav>
<p class="count">{count} · as of {now.astimezone(UTC):%H:%M:%S} UTC ·
<a href="/{query}">Refresh</a> · <a href="{escape(raw)}">Raw JSON</a></p>
{body}
</main>
<footer class="foot">
<p>Red: page. Yellow: warning. Green: resolved. Scripts and CI read the same inbox as JSON:
<code>curl localhost:9095/notifications</code>. Dead man's switch:
<a href="/heartbeat">/heartbeat</a>.</p>
</footer>
</body>
</html>
"""

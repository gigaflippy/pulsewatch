"""HTTP probing."""

from __future__ import annotations

import os
import re
import ssl
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from pulsewatch.config import Target

# Long enough for a TLS verification message, short enough for the API and SQLite.
MAX_ERROR_LENGTH = 200

# ssl errors end with the C source location, e.g. " (_ssl.c:1006)": noise for a reader.
_SSL_LOCATION = re.compile(r"\s*\(_ssl\.c:\d+\)$")


def _message(exc: BaseException) -> str:
    if isinstance(exc, OSError):
        # A socket errno has a standard text ("Connection refused"); asyncio's own
        # strerror is "Connect call failed ('10.0.0.1', 443)". An ssl errno is an
        # internal code, and DNS (gaierror) errnos are negative: both keep strerror.
        if not isinstance(exc, ssl.SSLError) and isinstance(exc.errno, int) and exc.errno > 0:
            return os.strerror(exc.errno)
        if exc.strerror:
            return str(exc.strerror)
    return str(exc)


def describe_error(exc: BaseException) -> str:
    """Short, single-line "ExceptionClass: reason" for a failed probe.

    httpx wraps the real cause (anyio, socket, ssl), and its own message is
    often generic ("All connection attempts failed"), so the reason comes from
    the innermost exception in the chain that has a message.
    """
    reason = ""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        text = " ".join(_message(current).split())
        if text:
            reason = text
        current = current.__cause__ or current.__context__
    reason = _SSL_LOCATION.sub("", reason)
    text = f"{type(exc).__name__}: {reason}" if reason else type(exc).__name__
    if len(text) > MAX_ERROR_LENGTH:
        text = text[: MAX_ERROR_LENGTH - 1] + "…"
    return text


@dataclass(frozen=True)
class ProbeResult:
    target: str
    region: str
    timestamp: datetime
    up: bool
    status_code: int | None
    latency_ms: float | None
    error: str | None


async def probe(client: httpx.AsyncClient, target: Target, region: str) -> ProbeResult:
    """Probe one target once. Never raises; failures become a down result."""
    started = time.perf_counter()
    ts = datetime.now(UTC)
    try:
        resp = await client.request(
            target.method,
            str(target.url),
            timeout=target.timeout_seconds,
            follow_redirects=True,
        )
    except httpx.TimeoutException:
        return ProbeResult(target.name, region, ts, False, None, None, "timeout")
    except httpx.HTTPError as exc:
        return ProbeResult(target.name, region, ts, False, None, None, describe_error(exc))

    latency_ms = (time.perf_counter() - started) * 1000
    up = resp.status_code in target.expected_status
    error = None if up else f"unexpected status {resp.status_code}"
    return ProbeResult(target.name, region, ts, up, resp.status_code, latency_ms, error)

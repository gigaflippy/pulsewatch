import errno
import os
import socket
import ssl

import httpx
import pytest

from pulsewatch.probe import MAX_ERROR_LENGTH, describe_error, probe


async def test_up(mock_client, targets):
    r = await probe(mock_client, targets[0], "eu-test")
    assert r.up is True
    assert r.status_code == 200
    assert r.latency_ms is not None and r.latency_ms >= 0
    assert r.error is None
    assert r.region == "eu-test"


async def test_unexpected_status_is_down(mock_client, targets):
    r = await probe(mock_client, targets[1], "eu-test")
    assert r.up is False
    assert r.status_code == 503
    assert r.error is not None and "503" in r.error


async def test_timeout_is_down_and_does_not_raise(mock_client, targets):
    r = await probe(mock_client, targets[2], "eu-test")
    assert r.up is False
    assert r.status_code is None
    assert r.latency_ms is None
    assert r.error == "timeout"


async def test_connection_error_is_down_and_does_not_raise(targets):
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    r = await probe(client, targets[0], "eu-test")
    assert r.up is False
    assert r.status_code is None
    assert r.latency_ms is None
    assert r.error == "ConnectError: connection refused"


def _chained(outer: BaseException, inner: BaseException) -> BaseException:
    """Build outer-from-inner the way httpx wraps httpcore/anyio errors."""
    try:
        try:
            raise inner
        except BaseException as e:
            raise outer from e
    except BaseException as e:
        return e


def test_describe_error_uses_the_innermost_reason_for_refused_connections():
    # What httpx really raises for a closed port: the useful part is at the bottom.
    refused = ConnectionRefusedError(errno.ECONNREFUSED, "Connect call failed ('127.0.0.1', 9)")
    attempts = _chained(OSError("All connection attempts failed"), refused)
    exc = _chained(httpx.ConnectError("All connection attempts failed"), attempts)
    assert describe_error(exc) == f"ConnectError: {os.strerror(errno.ECONNREFUSED)}"


def test_describe_error_dns_failure():
    gai = socket.gaierror(-2, "Name or service not known")
    exc = _chained(httpx.ConnectError("[Errno -2] Name or service not known"), gai)
    assert describe_error(exc) == "ConnectError: Name or service not known"


def test_describe_error_tls_failure_drops_the_source_location():
    cert = ssl.SSLCertVerificationError(
        1,
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
        "self-signed certificate (_ssl.c:1006)",
    )
    exc = _chained(httpx.ConnectError(str(cert)), cert)
    assert describe_error(exc) == (
        "ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
        "self-signed certificate"
    )


def test_describe_error_oserror_without_errno_uses_its_message():
    exc = _chained(httpx.ConnectError("outer"), OSError("All connection attempts failed"))
    assert describe_error(exc) == "ConnectError: All connection attempts failed"


def test_describe_error_without_a_message_is_just_the_class_name():
    assert describe_error(httpx.ConnectError("")) == "ConnectError"


def test_describe_error_skips_empty_inner_messages():
    exc = _chained(httpx.ReadError("Server closed the connection"), OSError())
    assert describe_error(exc) == "ReadError: Server closed the connection"


def test_describe_error_collapses_whitespace_and_is_capped():
    exc = httpx.RemoteProtocolError("bad\n  header\t" + "x" * 1000)
    text = describe_error(exc)
    assert text.startswith("RemoteProtocolError: bad header x")
    assert len(text) == MAX_ERROR_LENGTH
    assert text.endswith("…")


def test_describe_error_survives_a_cause_cycle():
    a = httpx.ConnectError("outer")
    b = OSError("inner")
    a.__cause__ = b
    b.__cause__ = a
    assert describe_error(a) == "ConnectError: inner"


@pytest.mark.parametrize(
    "exc_type", [httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError]
)
async def test_probe_records_class_and_reason(targets, exc_type):
    def fail(request: httpx.Request) -> httpx.Response:
        raise exc_type("Name or service not known")

    client = httpx.AsyncClient(transport=httpx.MockTransport(fail))
    r = await probe(client, targets[0], "eu-test")
    assert r.error == f"{exc_type.__name__}: Name or service not known"

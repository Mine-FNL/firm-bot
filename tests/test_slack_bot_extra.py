"""Extra coverage for the firm-bot Slack HTTP client.

Complements ``tests/test_slack_bot.py`` by pinning the defensive
response-handling branches of ``firm_bot.integrations.slack.bot``:
non-object / non-JSON / scalar response bodies, empty bodies, malformed
``/v1/firms`` payload shapes, health-check failure mapping, and the
best-effort error-body decoding in ``_http_error``.

No real Slack or firm-bot calls — ``urllib.request.urlopen`` is patched.
"""

from __future__ import annotations

import json
import urllib.error
from typing import Any
from unittest.mock import patch

import pytest

from firm_bot.integrations.slack import FirmBotClient, FirmBotClientError


class _FakeResponse:
    """Minimal stand-in for ``http.client.HTTPResponse``."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def close(self) -> None:
        return None

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_: Any) -> None:
        return None


class _UnreadableResponse:
    """Error body whose ``read()`` fails (e.g. dropped connection)."""

    def read(self) -> bytes:
        raise OSError("connection reset while reading error body")

    def close(self) -> None:
        return None


def _http_error(code: int, body: bytes = b"", fp: Any = None) -> urllib.error.HTTPError:
    """Build an HTTPError carrying either fake body or a custom fp."""
    return urllib.error.HTTPError(
        "http://h:7860/v1/firms/acme/query",
        code,
        "Error",
        {},
        fp if fp is not None else _FakeResponse(body),
    )


# ============================================================================
# query() — non-object response bodies
# ============================================================================


@pytest.mark.parametrize(
    ("body", "type_name"),
    [
        (b'[{"answer": "x"}]', "list"),
        (b"", "NoneType"),
    ],
)
def test_query_rejects_non_object_bodies(body: bytes, type_name: str) -> None:
    """A JSON list or an empty body from /query must not be returned as a dict."""
    client = FirmBotClient("http://h:7860", "k")
    with (
        patch("urllib.request.urlopen", return_value=_FakeResponse(body)),
        pytest.raises(FirmBotClientError) as ei,
    ):
        client.query("acme", "what is the cap?")
    assert "non-object body" in str(ei.value)
    assert type_name in str(ei.value)
    assert ei.value.status_code is None


# ============================================================================
# list_firms() — payload shape handling
# ============================================================================


def test_list_firms_accepts_bare_list_and_drops_non_dict_entries() -> None:
    payload = [{"slug": "acme"}, "stray", 7, {"slug": "globex"}]
    client = FirmBotClient("http://h:7860", "k")
    with patch(
        "urllib.request.urlopen",
        return_value=_FakeResponse(json.dumps(payload).encode("utf-8")),
    ):
        firms = client.list_firms()
    assert firms == [{"slug": "acme"}, {"slug": "globex"}]


@pytest.mark.parametrize(
    "payload",
    [
        {"firms": "acme", "data_dir": "/x"},
        {"firms": None},
        {"data_dir": "/x"},
    ],
)
def test_list_firms_returns_empty_for_malformed_firms_field(payload: dict[str, Any]) -> None:
    client = FirmBotClient("http://h:7860", "k")
    with patch(
        "urllib.request.urlopen",
        return_value=_FakeResponse(json.dumps(payload).encode("utf-8")),
    ):
        assert client.list_firms() == []


def test_list_firms_returns_empty_for_empty_response_body() -> None:
    """A 200 with no body parses as None and maps to an empty firm list."""
    client = FirmBotClient("http://h:7860", "k")
    with patch("urllib.request.urlopen", return_value=_FakeResponse(b"")):
        assert client.list_firms() == []


# ============================================================================
# health() — failure mapping
# ============================================================================


def test_health_returns_false_on_http_error() -> None:
    client = FirmBotClient("http://h:7860", "k")
    err = _http_error(503, b'{"detail":"model not loaded"}')
    with patch("urllib.request.urlopen", side_effect=err):
        assert client.health() is False


def test_health_returns_true_on_empty_ok_body() -> None:
    """An empty 2xx body is not an error — /healthz may return no payload."""
    client = FirmBotClient("http://h:7860", "k")
    with patch("urllib.request.urlopen", return_value=_FakeResponse(b"")):
        assert client.health() is True


# ============================================================================
# _request() — body validation
# ============================================================================


def test_request_rejects_non_json_body() -> None:
    client = FirmBotClient("http://h:7860", "k")
    with (
        patch("urllib.request.urlopen", return_value=_FakeResponse(b"<html>bad gateway</html>")),
        pytest.raises(FirmBotClientError) as ei,
    ):
        client.query("acme", "hi")
    assert "non-JSON body" in str(ei.value)
    assert "POST /v1/firms/acme/query" in str(ei.value)


def test_request_rejects_scalar_json_body() -> None:
    """Scalar JSON values are unexpected for every endpoint we call."""
    client = FirmBotClient("http://h:7860", "k")
    with (
        patch("urllib.request.urlopen", return_value=_FakeResponse(b'"pong"')),
        pytest.raises(FirmBotClientError) as ei,
    ):
        client.query("acme", "hi")
    assert "unexpected JSON scalar" in str(ei.value)
    assert "str" in str(ei.value)
    assert "POST /v1/firms/acme/query" in str(ei.value)


# ============================================================================
# _http_error() — best-effort error body decoding
# ============================================================================


def test_http_error_decodes_plain_text_body() -> None:
    client = FirmBotClient("http://h:7860", "k")
    err = _http_error(502, b"upstream exploded")
    with (
        patch("urllib.request.urlopen", side_effect=err),
        pytest.raises(FirmBotClientError) as ei,
    ):
        client.query("acme", "hi")
    assert ei.value.status_code == 502
    assert ei.value.body == "upstream exploded"
    assert "HTTP 502" in str(ei.value)


def test_http_error_ignores_unreadable_body() -> None:
    """A broken error-stream read must not mask the original HTTP status."""
    client = FirmBotClient("http://h:7860", "k")
    err = _http_error(500, fp=_UnreadableResponse())
    with (
        patch("urllib.request.urlopen", side_effect=err),
        pytest.raises(FirmBotClientError) as ei,
    ):
        client.query("acme", "hi")
    assert ei.value.status_code == 500
    assert ei.value.body is None
    assert "HTTP 500" in str(ei.value)

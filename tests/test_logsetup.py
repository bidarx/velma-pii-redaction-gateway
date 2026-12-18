import asyncio
import json
import logging

import httpx
import pytest
from websockets.asyncio.client import connect

from redaction_gateway import harness, logsetup
from redaction_gateway.harness import Stack

TOKEN = "test-token"


@pytest.fixture(autouse=True)
def clean_filters():
    logsetup.remove_log_filters()
    yield
    logsetup.remove_log_filters()


def record(msg: str, *args) -> logging.LogRecord:
    return logging.LogRecord("uvicorn.error", logging.DEBUG, __file__, 1, msg, args, None)


def run_filter(msg: str, *args):
    r = record(msg, *args)
    return logsetup.UvicornLogFilter().filter(r), r.getMessage()


def test_token_and_key_values_are_masked_wherever_they_appear():
    keep, text = run_filter('%s - "WebSocket %s" [accepted]', "127.0.0.1:5", "/ws?token=abc123&x=1")
    assert keep and text == '127.0.0.1:5 - "WebSocket /ws?x=1" [accepted]'.replace("/ws?x=1", "/ws?token=***&x=1")
    assert run_filter("< GET /api/calls?limit=5&token=s3cret HTTP/1.1")[1] == "< GET /api/calls?limit=5&token=*** HTTP/1.1"
    assert run_filter("< GET /v?api_key=KEY&audio_format=mp3 HTTP/1.1")[1] == "< GET /v?api_key=***&audio_format=mp3 HTTP/1.1"
    assert "s3cret" not in run_filter("GET /x?TOKEN=s3cret")[1]  # case does not matter


@pytest.mark.parametrize(
    "line",
    ["< Authorization: Bearer s3cret", "> Authorization: Bearer s3cret", "< authorization: Bearer s3cret", "< BINARY ff ff [3 bytes]", "> BINARY 49 44 [9 bytes]"],
)
def test_authorization_headers_and_binary_frames_are_dropped(line):
    assert run_filter(line)[0] is False


@pytest.mark.parametrize("line", ["< Host: 127.0.0.1:8080", "< TEXT '' [0 bytes]", "= connection is OPEN", "Started server process [1]"])
def test_everything_else_passes_unchanged(line):
    assert run_filter(line) == (True, line)


def test_install_is_idempotent_and_removable():
    logsetup.install_log_filters()
    logsetup.install_log_filters()
    for name in logsetup.LOGGERS:
        assert logging.getLogger(name).filters.count(logsetup._FILTER) == 1
    logsetup.remove_log_filters()
    assert all(logsetup._FILTER not in logging.getLogger(n).filters for n in logsetup.LOGGERS)


async def server_lines(monkeypatch, *, filtered: bool) -> str:
    """Everything uvicorn logs at debug while callers connect with a header, a URL token, and hit the API."""
    if not filtered:
        monkeypatch.setattr(harness, "install_log_filters", lambda: None)
    async with Stack("redact", log_level="debug") as stack:
        seen: list[str] = []
        handler = logging.Handler()
        handler.emit = lambda r: seen.append(r.getMessage())
        for name in ("uvicorn", "uvicorn.access"):
            logging.getLogger(name).addHandler(handler)
        try:
            async with connect(stack.ws_url, additional_headers={"Authorization": f"Bearer {stack.token}"}) as ws:
                await ws.send(b"\x00" * 2000)
                await ws.send("")
                try:
                    async for _ in ws:
                        pass
                except Exception:
                    pass
            async with connect(f"{stack.ws_url}?token={stack.token}") as ws:  # a browser, which cannot set headers
                await ws.send("")
                try:
                    async for _ in ws:
                        pass
                except Exception:
                    pass
            async with httpx.AsyncClient() as http:
                await http.get(f"{stack.http_url}/api/calls", params={"token": stack.token})
            await asyncio.sleep(0.1)
        finally:
            for name in ("uvicorn", "uvicorn.access"):
                logging.getLogger(name).removeHandler(handler)
    return "\n".join(seen)


async def test_the_token_is_in_no_uvicorn_log_line_at_debug_whether_sent_as_header_or_in_the_url(monkeypatch):
    lines = await server_lines(monkeypatch, filtered=True)
    assert "< GET /ws" in lines and "token=***" in lines, "the handshake was not logged, so this test proves nothing"
    assert TOKEN not in lines
    assert "authorization" not in lines.lower() and "< BINARY" not in lines


async def test_without_the_filter_the_same_run_does_log_the_token_in_a_header_and_a_url(monkeypatch):
    lines = await server_lines(monkeypatch, filtered=False)
    # the control: this is what the filter removes
    assert f"authorization: Bearer {TOKEN}" in lines.replace("Authorization", "authorization")  # header names are logged lower-case
    assert f"token={TOKEN}" in lines
    assert "< BINARY" in lines

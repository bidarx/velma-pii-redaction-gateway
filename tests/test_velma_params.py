import asyncio
import logging

import pytest

from redaction_gateway.errors import FailureKind, GatewayError
from redaction_gateway.mock_velma import ENDPOINT, create_mock_app
from redaction_gateway.harness import Served
from redaction_gateway.velma import StreamPool, VelmaStream, build_url, scrub, validate_audio_params


def test_container_formats_need_no_parameters():
    assert validate_audio_params({}) == {}
    assert validate_audio_params({"audio_format": "mp3"}) == {"audio_format": "mp3"}


def test_raw_formats_need_rate_and_channels():
    ok = {"audio_format": "mulaw", "sample_rate": "8000", "num_channels": "1"}
    assert validate_audio_params(ok) == ok
    with pytest.raises(ValueError):
        validate_audio_params({"audio_format": "mulaw", "sample_rate": "8000"})


@pytest.mark.parametrize(
    "params",
    [
        {"audio_format": "mp3", "sample_rate": "16000"},  # headers already carry it
        {"sample_rate": "16000", "num_channels": "1"},  # no audio_format
        {"audio_format": "mulaw", "sample_rate": "7000", "num_channels": "1"},
        {"audio_format": "s16le", "sample_rate": "16000", "num_channels": "9"},
        {"audio_format": "opus"},
        {"language": "english"},
    ],
)
def test_invalid_parameters_are_rejected(params):
    with pytest.raises(ValueError):
        validate_audio_params(params)


def test_padding_is_set_by_the_server_url_not_the_caller():
    url = build_url(
        "wss://x/ws", "KEY", {"audio_format": "mp3"}, start_padding_ms=250, end_padding_ms=50, speaker_diarization=False
    )
    assert "start_redaction_padding_ms=250" in url and "end_redaction_padding_ms=50" in url
    assert "speaker_diarization=false" in url and "audio_format=mp3" in url


def test_scrub_removes_the_key_in_both_forms():
    assert "SECRET" not in scrub("failed wss://h/p?api_key=SECRET&x=1 SECRET", "SECRET")
    assert "SECRET" not in scrub("api_key=SECRET", "")


async def test_pool_blocks_when_full_and_frees_on_release():
    pool = StreamPool(1, 0.05)
    slot = await pool.acquire()
    with pytest.raises(GatewayError) as err:
        await pool.acquire()
    assert err.value.kind is FailureKind.VELMA_CAPACITY
    slot.release()
    slot.release()  # releasing twice must not add a slot
    await pool.acquire()
    with pytest.raises(GatewayError):
        await asyncio.wait_for(pool.acquire(), 1)


KEY = "sk-live-0123456789abcdef"


async def test_the_key_never_reaches_a_log_handler_even_at_debug(caplog):
    caplog.set_level(logging.DEBUG)
    server = await Served(create_mock_app("redact")).start()
    try:
        url = f"ws://127.0.0.1:{server.port}{ENDPOINT}?api_key={KEY}&audio_format=mp3"
        async with VelmaStream(url, KEY, 5.0) as stream:
            await stream.send_audio(b"\xff" * 1600)
            await stream.end_audio()
            async for _ in stream.frames():
                pass
    finally:
        await server.stop()
    # Only the gateway's own connection is checked. The mock server in this process logs its side too.
    ours = [r for r in caplog.records if r.name.startswith("gateway")]
    handshake = [r for r in ours if "GET" in r.getMessage()]
    assert handshake, "the websocket library logged no request line, so this test proves nothing"
    assert not any(KEY in r.getMessage() for r in ours)
    assert any("api_key=***" in r.getMessage() for r in handshake)
    assert not any("BINARY" in r.getMessage() for r in ours)  # caller audio bytes are not logged either


async def test_a_bad_url_fails_without_the_key_in_the_error_or_the_logs(caplog):
    caplog.set_level(logging.DEBUG)
    from redaction_gateway.errors import FailureKind, GatewayError

    with pytest.raises(GatewayError) as err:
        async with VelmaStream(f"http://platform.modulate.ai/x?api_key={KEY}", KEY, 1.0):
            pass
    assert err.value.kind is FailureKind.VELMA_UNAVAILABLE
    assert KEY not in str(err.value) and KEY not in caplog.text

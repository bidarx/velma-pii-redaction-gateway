"""Client for Velma's streaming PII/PHI redaction endpoint.

Protocol: docs.modulate.ai/api-reference/redaction/streaming

1. Connect with ``api_key`` and the audio parameters in the query string.
2. Send audio as binary frames of any size, then an empty text frame.
3. Receive JSON frames, each optionally followed by one binary MP3 frame
   (see ``protocol.py`` for the pairing rules), then ``done``.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import AsyncIterator, Mapping
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI

from .errors import FailureKind, GatewayError

VELMA_STREAM_URL = "wss://platform.modulate.ai/api/velma-2-pii-phi-redaction-streaming"
VELMA_BATCH_STT_URL = "https://platform.modulate.ai/api/velma-2-stt-batch"

SELF_DESCRIBING = {"wav", "mp3", "ogg", "flac", "webm", "aac", "aiff"}
RAW_FORMATS = {
    "s8", "s16le", "s16be", "s24le", "s24be", "s32le", "s32be",
    "u8", "u16le", "u16be", "u24le", "u24be", "u32le", "u32be",
    "f32le", "f32be", "f64le", "f64be", "mulaw", "alaw",
}  # fmt: skip
SAMPLE_RATES = {8000, 11025, 16000, 22050, 32000, 44100, 48000, 96000}
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}([-_][A-Za-z0-9]+)*$")

# Close codes from the Velma docs.
_CLOSE_KINDS: dict[int, FailureKind] = {
    1003: FailureKind.BAD_AUDIO,
    4001: FailureKind.VELMA_AUTH,
    4003: FailureKind.VELMA_AUTH,
    4004: FailureKind.VELMA_AUTH,
    4029: FailureKind.VELMA_CREDITS,
    4031: FailureKind.VELMA_CREDITS,
    4030: FailureKind.VELMA_CAPACITY,
    1011: FailureKind.VELMA_UNAVAILABLE,
}


def scrub(text: str, api_key: str) -> str:
    """Remove the key (and any api_key=... value) before text is logged or stored."""
    if api_key:
        text = text.replace(api_key, "***")
    return re.sub(r"api_key=[^&\s\"']*", "api_key=***", text)


class _ScrubFilter(logging.Filter):
    """The websockets library logs the request line, query string included, at DEBUG.

    Connections log through this logger instead of ``websockets.client``. Every record has
    ``api_key=...`` masked before a handler sees it, and the first bytes of each audio frame,
    which the library also logs, are dropped.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if message.startswith(("> BINARY", "< BINARY")):
            return False
        record.msg = re.sub(r"api_key=[^&\s\"']*", "api_key=***", message)
        record.args = ()
        return True


_WS_LOGGER = logging.getLogger("gateway.velma.websocket")
_WS_LOGGER.addFilter(_ScrubFilter())


def validate_audio_params(params: Mapping[str, str]) -> dict[str, str]:
    """Check the caller's audio parameters against Velma's rules. Raises ValueError.

    Only ``audio_format``, ``sample_rate``, ``num_channels`` and ``language`` are
    taken from callers. Redaction padding is server policy.
    """
    out: dict[str, str] = {}
    fmt = params.get("audio_format", "").strip().lower()
    rate = params.get("sample_rate", "").strip()
    channels = params.get("num_channels", "").strip()
    language = params.get("language", "").strip()

    if fmt and fmt not in SELF_DESCRIBING | RAW_FORMATS:
        raise ValueError("audio_format is not supported")
    if not fmt and (rate or channels):
        raise ValueError("sample_rate and num_channels need audio_format")
    if fmt in SELF_DESCRIBING and (rate or channels):
        raise ValueError(f"do not send sample_rate or num_channels with {fmt}")
    if fmt in RAW_FORMATS:
        if not rate or not channels:
            raise ValueError(f"{fmt} needs sample_rate and num_channels")
        if not rate.isdigit() or int(rate) not in SAMPLE_RATES:
            raise ValueError("sample_rate must be one of " + ", ".join(map(str, sorted(SAMPLE_RATES))))
        if not channels.isdigit() or not 1 <= int(channels) <= 8:
            raise ValueError("num_channels must be 1 to 8")
    if language and not _LANGUAGE.match(language):
        raise ValueError("language is not a valid ISO 639-1 code")

    for name, value in (("audio_format", fmt), ("sample_rate", rate), ("num_channels", channels), ("language", language)):
        if value:
            out[name] = value
    return out


def build_url(
    base: str,
    api_key: str,
    audio: Mapping[str, str],
    *,
    start_padding_ms: int,
    end_padding_ms: int,
    speaker_diarization: bool,
) -> str:
    query = {
        "api_key": api_key,
        "speaker_diarization": "true" if speaker_diarization else "false",
        "start_redaction_padding_ms": start_padding_ms,
        "end_redaction_padding_ms": end_padding_ms,
        **audio,
    }
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{urlencode(query)}"


class VelmaStream:
    """One redaction stream. Use as ``async with``."""

    def __init__(self, url: str, api_key: str, connect_timeout_s: float):
        self._url = url
        self._api_key = api_key
        self._connect_timeout_s = connect_timeout_s
        self._ws: ClientConnection | None = None

    async def __aenter__(self) -> "VelmaStream":
        try:
            self._ws = await connect(
                self._url,
                open_timeout=self._connect_timeout_s,
                logger=_WS_LOGGER,
                max_size=8 << 20,
                ping_interval=20,
                ping_timeout=20,
            )
        except (OSError, TimeoutError, InvalidHandshake, InvalidURI, asyncio.TimeoutError) as exc:
            raise GatewayError(
                FailureKind.VELMA_UNAVAILABLE,
                scrub(f"could not connect to Velma: {type(exc).__name__}", self._api_key),
            ) from None
        return self

    async def __aexit__(self, *exc_info) -> None:
        if self._ws is not None:
            await self._ws.close()

    async def send_audio(self, chunk: bytes) -> None:
        assert self._ws is not None
        try:
            await self._ws.send(chunk)
        except ConnectionClosed:
            raise await self.closed_error() from None

    async def end_audio(self) -> None:
        """Tell Velma the audio is over so it flushes the last utterance."""
        assert self._ws is not None
        try:
            await self._ws.send("")
        except ConnectionClosed:
            raise await self.closed_error() from None

    async def frames(self) -> AsyncIterator[str | bytes]:
        """Every frame Velma sends, until the connection closes."""
        assert self._ws is not None
        try:
            async for frame in self._ws:
                yield frame
        except ConnectionClosed:
            return

    async def closed_error(self, had_error_message: bool = False) -> GatewayError:
        """Map the close code to a failure. Waits briefly for the code to arrive."""
        ws = self._ws
        code = None
        if ws is not None:
            try:
                await asyncio.wait_for(ws.wait_closed(), 2.0)
            except asyncio.TimeoutError:
                pass
            code = ws.close_code
        default = FailureKind.VELMA_ERROR if had_error_message else FailureKind.VELMA_UNAVAILABLE
        return GatewayError(_CLOSE_KINDS.get(code or 0, default), f"Velma closed the stream with code {code}")


class StreamPool:
    """Caps concurrent Velma streams. Velma's default is 3 per model.

    A call that cannot get a slot within ``wait_s`` is blocked with
    ``velma_capacity`` instead of waiting silently on a live call.
    """

    def __init__(self, max_streams: int, wait_s: float):
        self._sem = asyncio.Semaphore(max_streams)
        self._wait_s = wait_s
        self.max_streams = max_streams
        self.in_use = 0

    async def acquire(self) -> "_Slot":
        try:
            await asyncio.wait_for(self._sem.acquire(), self._wait_s)
        except asyncio.TimeoutError:
            raise GatewayError(
                FailureKind.VELMA_CAPACITY, f"all {self.max_streams} Velma stream slots are busy"
            ) from None
        self.in_use += 1
        return _Slot(self)

    def _release(self) -> None:
        self.in_use -= 1
        self._sem.release()


class _Slot:
    def __init__(self, pool: StreamPool):
        self._pool = pool
        self._released = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._pool._release()

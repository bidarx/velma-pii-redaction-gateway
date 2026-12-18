"""Where redacted output goes. A sink only ever receives events built by ``protocol.Pairing``.

Raw audio and raw Velma frames never reach this module. The caller's audio goes
to Velma and nowhere else.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from pathlib import Path
from typing import Protocol

import httpx
from starlette.websockets import WebSocket, WebSocketDisconnect

from .errors import ClientGone
from .protocol import Clip, DoneOut, Event, UtteranceOut

log = logging.getLogger("gateway.sinks")


def _clip_json(clip: Clip | None) -> dict | None:
    return None if clip is None else {"start_ms": clip.start_ms, "duration_ms": clip.duration_ms}


def utterance_json(ev: UtteranceOut) -> dict:
    """Whitelisted fields only. Unknown fields from Velma are not passed on."""
    return {
        "type": "utterance",
        "utterance": {
            "utterance_uuid": ev.uuid,
            "text": ev.text,
            "start_ms": ev.start_ms,
            "duration_ms": ev.duration_ms,
            "speaker": ev.speaker,
            "language": ev.language,
        },
        "redacted_audio": _clip_json(ev.clip),
    }


def done_json(ev: DoneOut) -> dict:
    return {"type": "done", "duration_ms": ev.duration_ms, "trailing_redacted_audio": _clip_json(ev.trailing)}


class Sink(Protocol):
    name: str

    async def handle(self, call_id: str, event: Event) -> None: ...

    async def finish(self, call_id: str, status: str, duration_ms: int | None) -> None: ...


class ClientSink:
    """Hands redacted output back to the caller, in the same frame order Velma uses."""

    name = "client"

    def __init__(self, ws: WebSocket):
        self._ws = ws

    async def send_json(self, payload: dict) -> None:
        try:
            await self._ws.send_text(json.dumps(payload))
        except (WebSocketDisconnect, RuntimeError):
            raise ClientGone() from None

    async def handle(self, call_id: str, event: Event) -> None:
        if isinstance(event, UtteranceOut):
            await self.send_json(utterance_json(event))
        elif isinstance(event, DoneOut):
            await self.send_json(done_json(event))
        else:
            return
        if event.audio is not None:  # type: ignore[union-attr]
            try:
                await self._ws.send_bytes(event.audio)  # type: ignore[union-attr]
            except (WebSocketDisconnect, RuntimeError):
                raise ClientGone() from None

    async def finish(self, call_id: str, status: str, duration_ms: int | None) -> None:
        return None


class FileSink:
    """``<out_dir>/<call_id>/transcript.jsonl`` and ``redacted.mp3``."""

    name = "file"

    def __init__(self, out_dir: str):
        self._root = Path(out_dir)

    def call_dir(self, call_id: str) -> Path:
        return self._root / call_id

    async def handle(self, call_id: str, event: Event) -> None:
        if isinstance(event, UtteranceOut):
            await asyncio.to_thread(self._write, call_id, json.dumps(utterance_json(event)), event.audio)
        elif isinstance(event, DoneOut) and event.audio is not None:
            await asyncio.to_thread(self._write, call_id, None, event.audio)

    def _write(self, call_id: str, line: str | None, audio: bytes | None) -> None:
        folder = self.call_dir(call_id)
        folder.mkdir(parents=True, exist_ok=True)
        if line is not None:
            with open(folder / "transcript.jsonl", "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        if audio is not None:
            with open(folder / "redacted.mp3", "ab") as fh:
                fh.write(audio)

    async def finish(self, call_id: str, status: str, duration_ms: int | None) -> None:
        return None


class WebhookSink:
    """POSTs each redacted utterance as JSON. No audio bytes. Signed when a secret is set."""

    name = "webhook"

    def __init__(
        self,
        url: str,
        secret: str,
        client: httpx.AsyncClient,
        timeout_s: float,
        retries: int = 2,
        backoff_s: float = 0.5,
    ):
        self._url = url
        self._secret = secret
        self._client = client
        self._timeout = timeout_s
        self._retries = retries
        self._backoff_s = backoff_s
        self._sent: dict[str, int] = {}  # utterances posted per call, for the sequence numbers

    async def _post(self, payload: dict) -> None:
        """POST with retries on network errors, 5xx and 429. Raises after the last attempt."""
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if self._secret:
            digest = hmac.new(self._secret.encode(), body, hashlib.sha256).hexdigest()
            headers["X-Gateway-Signature"] = f"sha256={digest}"
        for attempt in range(self._retries + 1):
            try:
                response = await self._client.post(self._url, content=body, headers=headers, timeout=self._timeout)
                if response.status_code < 500 and response.status_code != 429:
                    response.raise_for_status()  # other 4xx: retrying will not help
                    return
                error: Exception = httpx.HTTPStatusError(
                    f"HTTP {response.status_code}", request=response.request, response=response
                )
            except httpx.TransportError as exc:
                error = exc
            if attempt == self._retries:
                raise error
            await asyncio.sleep(self._backoff_s * 2**attempt)

    async def handle(self, call_id: str, event: Event) -> None:
        if isinstance(event, UtteranceOut):
            sequence = self._sent.get(call_id, 0)
            payload = utterance_json(event)
            payload.update(event="utterance", call_id=call_id, sequence=sequence)
            payload.pop("type")
            self._sent[call_id] = sequence + 1  # a failed post still takes its number, so the receiver sees a gap
            await self._post(payload)

    async def finish(self, call_id: str, status: str, duration_ms: int | None) -> None:
        # "utterances" is how many were queued for this call. A receiver that got fewer knows some are missing.
        await self._post(
            {
                "event": "call.completed",
                "call_id": call_id,
                "status": status,
                "duration_ms": duration_ms,
                "utterances": self._sent.pop(call_id, 0),
            }
        )


_LLM_SYSTEM = (
    "You summarise phone call transcripts in three sentences. Sensitive values were removed before you "
    "received the text and appear as empty tags such as <pii:name></pii:name> or <phi></phi>. "
    "Never guess what a tag hides."
)


class LLMSink:
    """Hands the redacted transcript of a finished call to an OpenAI-compatible chat endpoint.

    Skipped for calls that were blocked or aborted. The summary lands in
    ``<out_dir>/<call_id>/llm_summary.txt``.
    """

    name = "llm"

    def __init__(
        self, base_url: str, api_key: str, model: str, out_dir: str, client: httpx.AsyncClient, timeout_s: float
    ):
        self._url = f"{base_url}/chat/completions"
        self._api_key = api_key
        self._model = model
        self._root = Path(out_dir)
        self._client = client
        self._timeout = timeout_s
        self._lines: dict[str, list[str]] = {}

    async def handle(self, call_id: str, event: Event) -> None:
        if isinstance(event, UtteranceOut):
            self._lines.setdefault(call_id, []).append(f"Speaker {event.speaker}: {event.text}")

    async def finish(self, call_id: str, status: str, duration_ms: int | None) -> None:
        lines = self._lines.pop(call_id, [])
        if status != "completed" or not lines:
            return
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        response = await self._client.post(
            self._url,
            headers=headers,
            timeout=self._timeout,
            json={
                "model": self._model,
                "messages": [
                    {"role": "system", "content": _LLM_SYSTEM},
                    {"role": "user", "content": "\n".join(lines)},
                ],
            },
        )
        response.raise_for_status()
        summary = response.json()["choices"][0]["message"]["content"]
        folder = self._root / call_id
        await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread((folder / "llm_summary.txt").write_text, summary, "utf-8")

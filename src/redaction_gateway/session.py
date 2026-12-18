"""One call: caller audio in, redacted output out, guard in between."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from starlette.websockets import WebSocket, WebSocketDisconnect

from .config import Settings
from .errors import ClientGone, FailureKind, GatewayError
from .guard import Guard
from .protocol import DoneOut, ErrorOut, Pairing, ProtocolViolation
from .sinks import ClientSink, Sink
from .store import Store
from .velma import StreamPool, VelmaStream, build_url, scrub, validate_audio_params

log = logging.getLogger("gateway.session")

BLOCKED_CLOSE_CODE = 4500
WATCHDOG_TICK_S = 0.1
TRIP_DRAIN_S = 2.0  # how long already-queued output may take to leave after a trip
_END = object()


@dataclass
class Deps:
    settings: Settings
    store: Store
    pool: StreamPool
    make_sinks: Callable[[], Sequence[Sink]]


class Inbox:
    """Reads the caller's socket from the moment it connects, before Velma is involved.

    Audio waits here (bounded by bytes) while Velma connects. Reading early is what lets the
    gateway see an idle caller and refuse it a Velma slot.
    """

    def __init__(self, ws: WebSocket, max_bytes: int):
        self._ws = ws
        self._max_bytes = max_bytes
        self._queue: asyncio.Queue = asyncio.Queue()
        self._queued_bytes = 0
        self.first_audio_at: float | None = None
        self.total_bytes = 0  # every audio byte received, for the data-rate check
        self.last_input_at = time.monotonic()
        self.ended = False
        self._input = asyncio.Event()
        self.task = asyncio.create_task(self._read(), name="inbox")

    async def _read(self) -> None:
        while True:
            message = await self._ws.receive()
            if message["type"] == "websocket.disconnect":
                raise ClientGone()
            self.last_input_at = time.monotonic()
            data = message.get("bytes")
            if data is not None:
                self.total_bytes += len(data)
                if self.first_audio_at is None:
                    self.first_audio_at = self.last_input_at
                    self._input.set()
                if self._queued_bytes + len(data) > self._max_bytes:
                    raise GatewayError(FailureKind.BACKLOG, "audio is arriving faster than Velma takes it")
                self._queued_bytes += len(data)
                self._queue.put_nowait(data)
                continue
            if message.get("text") == "":
                self.ended = True
                self._input.set()
                self._queue.put_nowait(_END)
                return
            raise GatewayError(FailureKind.BAD_REQUEST, "expected audio or an empty end-of-audio text frame")

    async def wait_for_input(self, timeout_s: float) -> None:
        """Block until the first audio (or the end marker) arrives. Raises on idle or a reader failure."""
        waiter = asyncio.create_task(self._input.wait())
        try:
            await asyncio.wait({waiter, self.task}, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
        if self.task.done():
            self.task.result()  # raises ClientGone or the GatewayError the reader hit
        if not self._input.is_set():
            raise GatewayError(FailureKind.IDLE, f"no audio within {timeout_s:g}s of connecting")

    async def get(self) -> object:
        item = await self._queue.get()
        if item is not _END:
            self._queued_bytes -= len(item)
        return item

    async def close(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


async def run_call(ws: WebSocket, deps: Deps, params: Mapping[str, str]) -> None:
    """Runs one accepted caller connection to its end. Never raises."""
    s = deps.settings
    call_id = uuid.uuid4().hex[:12]
    started = time.monotonic()
    deps.store.start_call(call_id)
    client = ClientSink(ws)
    guard = Guard([client, *deps.make_sinks()], deps.store, call_id, s.drain_timeout_s)
    status = "completed"
    slot = None
    inbox: Inbox | None = None
    try:
        try:
            audio = validate_audio_params(params)
        except ValueError as exc:
            guard.trip(FailureKind.BAD_AUDIO, str(exc))
            await _send_quiet(client, {"type": "blocked", "reason": "bad_params", "detail": str(exc)})
            status = "blocked"
        else:
            # "ready" means: send audio now. Velma is contacted only once audio has arrived.
            await client.send_json({"type": "ready", "call_id": call_id})
            inbox = Inbox(ws, s.max_buffered_bytes)
            await inbox.wait_for_input(s.idle_timeout_s)
            slot = await deps.pool.acquire()
            url = build_url(
                s.velma_url,
                s.velma_api_key,
                audio,
                start_padding_ms=s.start_padding_ms,
                end_padding_ms=s.end_padding_ms,
                speaker_diarization=s.speaker_diarization,
            )
            realtime = params.get("realtime", "true").lower() != "false"
            async with VelmaStream(url, s.velma_api_key, s.velma_connect_timeout_s) as velma:
                await _pump(velma, inbox, guard, s, call_id, started, realtime)
    except GatewayError as exc:
        guard.trip(exc.kind, scrub(str(exc), s.velma_api_key))
        status = "blocked"
    except ClientGone:
        status = "aborted"
    except Exception as exc:  # anything unexpected fails closed too
        # No traceback: it can carry a URL with the Velma key in it.
        log.error("call %s: unexpected %s: %s", call_id, type(exc).__name__, scrub(str(exc), s.velma_api_key))
        guard.trip(FailureKind.INTERNAL, f"unexpected {type(exc).__name__}")
        status = "blocked"
    finally:
        if slot is not None:
            slot.release()
        if inbox is not None:
            await inbox.close()

    if guard.tripped is not None:
        status = "blocked"
        # Events queued before the trip were already validated: let them out, briefly, so the caller
        # sees an utterance together with its audio. Then nothing but the blocked message may use the socket.
        await guard.drain(TRIP_DRAIN_S)
        await guard.stop()
        if guard.tripped is not FailureKind.BAD_AUDIO:
            await _send_quiet(client, {"type": "blocked", "reason": guard.tripped.value})
    elif guard.client_gone:
        status = "aborted"

    duration_ms = int((time.monotonic() - started) * 1000)
    await guard.finish(status, duration_ms)
    deps.store.end_call(call_id, status, guard.tripped.value if guard.tripped else None, duration_ms)
    try:
        if status == "completed":
            await ws.close(code=1000)
        else:
            await ws.close(code=BLOCKED_CLOSE_CODE if status == "blocked" else 1001)
    except (RuntimeError, WebSocketDisconnect):
        pass  # the caller has already gone


async def _send_quiet(client: ClientSink, payload: dict) -> None:
    try:
        await client.send_json(payload)
    except ClientGone:
        pass


async def _pump(
    velma: VelmaStream, inbox: Inbox, guard: Guard, s: Settings, call_id: str, started: float, realtime: bool
) -> None:
    end_sent_at: list[float] = []

    async def write_velma() -> None:
        while True:
            item = await inbox.get()
            if item is _END:
                await velma.end_audio()
                end_sent_at.append(time.monotonic())
                return
            await velma.send_audio(item)  # type: ignore[arg-type]

    async def read_velma() -> None:
        pairing = Pairing()
        async for frame in velma.frames():
            try:
                events = pairing.text(frame) if isinstance(frame, str) else pairing.binary(frame)
            except ProtocolViolation as exc:
                raise GatewayError(FailureKind.PROTOCOL, str(exc)) from None
            for event in events:
                if isinstance(event, ErrorOut):
                    raise await velma.closed_error(had_error_message=True)
                lag_ms = None
                # Lag only means something when audio arrives in real time.
                if realtime and inbox.first_audio_at is not None and hasattr(event, "end_ms"):
                    lag_ms = int((time.monotonic() - inbox.first_audio_at) * 1000) - event.end_ms
                await guard.deliver(event, lag_ms)
                if isinstance(event, DoneOut):
                    return
        raise await velma.closed_error()

    async def watchdog() -> None:
        deadline = started + s.max_call_s
        # Data-rate check: over each window of rate_window_s the caller must send min_audio_bytes_per_s.
        window_started, window_bytes = time.monotonic(), inbox.total_bytes  # bytes buffered while Velma connected do not count
        while True:
            await asyncio.sleep(WATCHDOG_TICK_S)
            now = time.monotonic()
            if s.min_audio_bytes_per_s and not inbox.ended and inbox.first_audio_at is not None:
                if window_started < inbox.first_audio_at:  # the first window starts with the first audio
                    window_started, window_bytes = inbox.first_audio_at, 0
                if now - window_started >= s.rate_window_s:
                    rate = (inbox.total_bytes - window_bytes) / (now - window_started)
                    if rate < s.min_audio_bytes_per_s:
                        raise GatewayError(
                            FailureKind.SLOW_CALLER,
                            f"audio arrived at {rate:.0f} bytes/s, below the minimum of {s.min_audio_bytes_per_s}",
                        )
                    window_started, window_bytes = now, inbox.total_bytes
            if now > deadline:
                raise GatewayError(FailureKind.MAX_DURATION, f"call ran past {s.max_call_s:g}s")
            if end_sent_at:
                if now - end_sent_at[0] > s.done_timeout_s:
                    raise GatewayError(FailureKind.STALL, f"no done message {s.done_timeout_s:g}s after the audio ended")
            elif not inbox.ended and now - inbox.last_input_at > s.idle_timeout_s:
                raise GatewayError(FailureKind.IDLE, f"no audio for {s.idle_timeout_s:g}s")

    main = asyncio.create_task(read_velma(), name=f"{call_id}-read-velma")
    helpers = [
        asyncio.create_task(write_velma(), name=f"{call_id}-write-velma"),
        asyncio.create_task(watchdog(), name=f"{call_id}-watchdog"),
        inbox.task,  # surfaces ClientGone, backlog and bad frames from the caller's side
    ]
    tasks = {main, *helpers}
    pending = set(tasks)
    try:
        while main in pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task is not main:
                    task.result()  # re-raises a helper failure
        main.result()
    finally:
        for task in tasks:
            if task is not inbox.task:
                task.cancel()
        await asyncio.gather(*(t for t in tasks if t is not inbox.task), return_exceptions=True)

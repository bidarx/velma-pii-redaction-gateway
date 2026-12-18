"""The fail-closed guard. Every redacted event reaches a sink through ``Guard.deliver``.

Each sink has its own queue and worker, so a slow caller socket does not delay the
webhook, and the other way round. Order is kept within a sink. Once the guard trips,
``deliver`` accepts nothing new: a late Velma frame, a retry or a slow task cannot push
output past that point. Events that were already validated and queued are still sent
(briefly: see ``drain``), so every sink ends up with the same prefix of the call.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Sequence

from .errors import ClientGone, FailureKind, GatewayError
from .protocol import DoneOut, Event, UtteranceOut, tag_counts
from .sinks import Sink
from .store import Store

log = logging.getLogger("gateway.guard")

QUEUE_EVENTS = 1000  # per sink. A sink this far behind is not keeping up.


class _Worker:
    def __init__(self, guard: "Guard", sink: Sink):
        self.guard = guard
        self.sink = sink
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_EVENTS)
        self.task = asyncio.create_task(self._run(), name=f"{guard.call_id}-sink-{sink.name}")

    async def _run(self) -> None:
        while True:
            event = await self.queue.get()
            try:
                await self.sink.handle(self.guard.call_id, event)
            except ClientGone:
                self.guard.client_gone = True
            except Exception as exc:  # a failing sink must not stop the others
                self.guard._sink_failed(self.sink.name, exc)
            finally:
                self.queue.task_done()


class Guard:
    def __init__(self, sinks: Sequence[Sink], store: Store, call_id: str, drain_timeout_s: float = 30.0):
        self._sinks = list(sinks)
        self._store = store
        self.call_id = call_id
        self._drain_timeout_s = drain_timeout_s
        self._workers: list[_Worker] | None = None
        self.tripped: FailureKind | None = None
        self.client_gone = False
        self.sink_errors = 0

    def trip(self, kind: FailureKind, detail: str) -> bool:
        """Stop all output. Returns False if it had already tripped."""
        if self.tripped is not None:
            return False
        self.tripped = kind
        log.warning("call %s blocked: %s (%s)", self.call_id, kind.value, detail)
        self._store.add_event(self.call_id, "trip", {"reason": kind.value, "detail": detail})
        return True

    async def deliver(self, event: Event, lag_ms: int | None) -> None:
        """Hand a redacted event to every sink. Returns once it is queued, not once it is sent."""
        if self.tripped is not None:
            return
        if self.client_gone:
            raise ClientGone()
        if self._workers is None:
            self._workers = [_Worker(self, sink) for sink in self._sinks]
        for worker in self._workers:
            try:
                worker.queue.put_nowait(event)
            except asyncio.QueueFull:
                if worker.sink.name == "client":
                    raise GatewayError(FailureKind.BACKLOG, "the caller is not reading its output") from None
                self._sink_failed(worker.sink.name, OverflowError())
        if isinstance(event, UtteranceOut):
            self._store.add_event(
                self.call_id,
                "utterance",
                {
                    "utterance_uuid": event.uuid,
                    "start_ms": event.start_ms,
                    "duration_ms": event.duration_ms,
                    "speaker": event.speaker,
                    "language": event.language,
                    "chars": len(event.text),
                    "tags": tag_counts(event.text),
                    "audio_window": None
                    if event.clip is None
                    else {"start_ms": event.clip.start_ms, "duration_ms": event.clip.duration_ms},
                    "lag_ms": lag_ms,
                },
            )
        elif isinstance(event, DoneOut):
            self._store.add_event(self.call_id, "done", {"duration_ms": event.duration_ms})

    async def drain(self, timeout_s: float | None = None) -> None:
        """Wait for every sink to send what is queued, up to ``timeout_s`` (default: the drain timeout)."""
        if not self._workers:
            return
        timeout_s = self._drain_timeout_s if timeout_s is None else timeout_s
        try:
            await asyncio.wait_for(asyncio.gather(*(worker.queue.join() for worker in self._workers)), timeout_s)
        except asyncio.TimeoutError:
            self.sink_errors += 1
            log.warning("call %s: sinks did not finish within %.0fs", self.call_id, timeout_s)
            self._store.add_event(self.call_id, "sink_error", {"sink": "all", "error": "DrainTimeout"})

    async def stop(self) -> None:
        """Stop the sink workers. Output still queued after a drain is dropped."""
        workers, self._workers = self._workers or [], []
        for worker in workers:
            worker.task.cancel()
        await asyncio.gather(*(worker.task for worker in workers), return_exceptions=True)

    async def finish(self, status: str, duration_ms: int | None) -> None:
        if self.tripped is None and not self.client_gone:
            await self.drain()
        await self.stop()
        results = await asyncio.gather(
            *(sink.finish(self.call_id, status, duration_ms) for sink in self._sinks), return_exceptions=True
        )
        for sink, result in zip(self._sinks, results):
            if isinstance(result, Exception):
                self._sink_failed(sink.name, result)

    def _sink_failed(self, name: str, exc: BaseException) -> None:
        self.sink_errors += 1
        log.warning("call %s: sink %s failed: %s", self.call_id, name, type(exc).__name__)
        self._store.add_event(self.call_id, "sink_error", {"sink": name, "error": type(exc).__name__})

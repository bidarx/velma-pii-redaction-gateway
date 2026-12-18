import asyncio

import pytest

from redaction_gateway.errors import ClientGone, FailureKind
from redaction_gateway.guard import Guard
from redaction_gateway.protocol import UtteranceOut
from redaction_gateway.store import Store


class Recorder:
    def __init__(self, name, gate=None, fail=None):
        self.name = name
        self.seen = []
        self.finished = None
        self._gate = gate
        self._fail = fail

    async def handle(self, call_id, event):
        if self._gate is not None:
            await self._gate.wait()
        if self._fail is not None:
            raise self._fail
        self.seen.append(event)

    async def finish(self, call_id, status, duration_ms):
        self.finished = status


def event(text="hi"):
    return UtteranceOut("u", text, 0, 1, 1, "en", None, None)


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "a.db"))
    s.start_call("c")
    return s


async def test_nothing_new_is_accepted_after_the_guard_trips(store):
    sink = Recorder("a")
    guard = Guard([sink], store, "c")
    await guard.deliver(event("one"), None)
    assert guard.trip(FailureKind.VELMA_ERROR, "boom")
    assert not guard.trip(FailureKind.STALL, "later")  # first reason wins
    await guard.deliver(event("two"), None)
    await guard.drain()
    await guard.stop()
    assert [e.text for e in sink.seen] == ["one"]
    assert guard.tripped is FailureKind.VELMA_ERROR


async def test_events_queued_before_a_trip_are_still_sent_to_every_sink(store):
    gate = asyncio.Event()
    slow, fast = Recorder("slow", gate=gate), Recorder("fast")
    guard = Guard([slow, fast], store, "c")
    await guard.deliver(event("one"), None)
    await guard.deliver(event("two"), None)
    guard.trip(FailureKind.PROTOCOL, "x")
    gate.set()
    await guard.drain()
    await guard.stop()
    assert [e.text for e in slow.seen] == [e.text for e in fast.seen] == ["one", "two"]  # same prefix everywhere


async def test_a_slow_sink_does_not_delay_the_others(store):
    never = asyncio.Event()
    stuck, fast = Recorder("stuck", gate=never), Recorder("fast")
    guard = Guard([stuck, fast], store, "c")
    for text in ("a", "b", "c"):
        await guard.deliver(event(text), None)
    for _ in range(50):
        if len(fast.seen) == 3:
            break
        await asyncio.sleep(0.01)
    assert [e.text for e in fast.seen] == ["a", "b", "c"] and stuck.seen == []
    await guard.stop()


async def test_a_failing_sink_is_recorded_and_does_not_stop_the_others(store):
    good = Recorder("good")
    guard = Guard([Recorder("broken", fail=OSError("disk full")), good], store, "c")
    await guard.deliver(event(), None)
    await guard.drain()
    await guard.stop()
    assert good.seen and guard.sink_errors == 1
    kinds = [e["kind"] for e in store.call("c")["events"]]
    assert "sink_error" in kinds and "utterance" in kinds


async def test_a_caller_who_left_is_reported_on_the_next_delivery(store):
    guard = Guard([Recorder("client", fail=ClientGone())], store, "c")
    await guard.deliver(event(), None)
    await guard.drain()
    assert guard.client_gone
    with pytest.raises(ClientGone):
        await guard.deliver(event(), None)
    await guard.stop()


async def test_a_sink_that_never_finishes_is_given_up_on_after_the_drain_timeout(store):
    never = asyncio.Event()
    guard = Guard([Recorder("stuck", gate=never)], store, "c", drain_timeout_s=0.1)
    await guard.deliver(event(), None)
    await guard.finish("completed", 10)  # returns instead of hanging
    assert guard.sink_errors == 1

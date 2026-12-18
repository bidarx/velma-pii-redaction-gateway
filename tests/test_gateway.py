"""End-to-end: real gateway, real HTTP and WebSocket stack, mock Velma."""

import asyncio
import hashlib
import hmac
import json
import logging

import httpx
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from redaction_gateway.client import stream_file
from redaction_gateway.harness import Stack

from conftest import clip_path

FAST = 40  # playback speed


async def messages(ws) -> list[dict]:
    """Every JSON message until the socket closes, however it closes."""
    out = []
    try:
        async for frame in ws:
            if isinstance(frame, str):
                out.append(json.loads(frame))
    except ConnectionClosed:
        pass
    return out


async def play(stack, clip, **kw):
    return await stream_file(stack.ws_url, stack.token, clip_path(clip), duration_s=clip["duration_sec"], speed=FAST, **kw)


def everything_written(stack) -> str:
    """Every byte the gateway wrote or sent on to a sink, as text."""
    out = [json.dumps(stack.capture.state.webhooks), json.dumps(stack.capture.state.llm)]
    for path in stack.dir.rglob("*"):
        if path.is_file():
            out.append(path.read_bytes().decode("latin-1"))
    return "\n".join(out)


async def test_redacted_output_reaches_every_sink_and_the_value_reaches_none(clip):
    async with Stack("redact") as stack:
        result = await play(stack, clip)
        await asyncio.sleep(0.2)

        assert result.done and result.blocked_reason is None and result.close_code == 1000
        assert len(result.utterances) == 3
        assert "<pii:professional_license_number></pii:professional_license_number>" in result.wire_text
        assert result.audio

        folder = stack.dir / "out" / result.call_id
        lines = [json.loads(line) for line in (folder / "transcript.jsonl").read_text().splitlines()]
        assert [line["utterance"]["text"] for line in lines] == [u["text"] for u in result.utterances]
        assert (folder / "redacted.mp3").read_bytes() == result.audio
        assert (folder / "llm_summary.txt").read_text() == "Summary of 3 line(s)."

        hooks = stack.capture.state.webhooks
        events = [json.loads(h["body"])["event"] for h in hooks]
        assert events == ["utterance"] * 3 + ["call.completed"]
        first = hooks[0]
        expected = hmac.new(b"hook-secret", first["body"].encode(), hashlib.sha256).hexdigest()
        assert first["headers"]["x-gateway-signature"] == f"sha256={expected}"
        assert json.loads(hooks[-1]["body"])["status"] == "completed"

        (llm,) = stack.capture.state.llm
        assert "<pii:professional_license_number>" in llm["messages"][-1]["content"]
        assert clip["value"] not in everything_written(stack) + result.wire_text

        assert "thanks for picking up" not in stack.store.dump()  # the audit log holds counts and timings, never text
        detail = stack.store.call(result.call_id)
        assert detail["status"] == "completed" and detail["utterances"] == 3 and detail["redactions"] == 1


FAILURES = [
    ("error", "velma_unavailable"),
    ("drop", "velma_unavailable"),
    ("credits", "velma_credits"),
    ("auth", "velma_auth"),
    ("capacity", "velma_capacity"),
    ("binary_orphan", "protocol"),
    ("tag_content", "protocol"),
    ("unknown_type", "protocol"),
    ("missing_binary", "protocol"),
]


@pytest.mark.parametrize(("scenario", "reason"), FAILURES)
async def test_any_velma_failure_stops_all_output(clip, scenario, reason):
    async with Stack(scenario) as stack:
        result = await play(stack, clip)
        await asyncio.sleep(0.2)

        assert result.blocked_reason == reason
        assert result.close_code == 4500 and not result.done
        assert len(result.utterances) <= 1  # only what arrived before the failure
        assert result.messages[-1] == {"type": "blocked", "reason": reason}

        # nothing sensitive, and nothing after the trip, anywhere
        assert clip["value"] not in everything_written(stack) + result.wire_text
        assert not stack.capture.state.llm
        events = [json.loads(h["body"]) for h in stack.capture.state.webhooks]
        assert events[-1]["event"] == "call.completed" and events[-1]["status"] == "blocked"
        assert sum(e["event"] == "utterance" for e in events) == len(result.utterances)

        detail = stack.store.call(result.call_id)
        assert detail["status"] == "blocked" and detail["reason"] == reason
        assert any(e["kind"] == "trip" for e in detail["events"])


async def test_stall_after_end_of_audio_blocks(clip):
    async with Stack("stall", done_timeout_s=0.3) as stack:
        result = await play(stack, clip)
        assert result.blocked_reason == "stall" and not result.utterances


async def test_invalid_audio_parameters_never_reach_velma(clip):
    async with Stack("redact") as stack:
        result = await play(stack, clip, audio_params={"audio_format": "mp3", "sample_rate": "16000"})
        assert result.blocked_reason == "bad_params"
        assert result.messages[-1]["detail"]
        assert stack.mock.state.connections == 0


async def test_no_free_stream_slot_blocks_without_calling_velma(clip):
    async with Stack("redact") as stack:
        held = [await stack.pool.acquire() for _ in range(stack.pool.max_streams)]
        result = await play(stack, clip)
        assert result.blocked_reason == "velma_capacity" and not result.utterances
        assert stack.mock.state.connections == 0
        for slot in held:
            slot.release()
        assert (await play(stack, clip)).done  # the slot comes back


async def test_wrong_token_is_refused_before_anything_else(clip):
    async with Stack("redact") as stack:
        with pytest.raises(InvalidStatus):
            await stream_file(stack.ws_url, "wrong", clip_path(clip), speed=FAST)
        assert stack.mock.state.connections == 0 and not stack.store.calls()


async def test_padding_is_server_policy_and_callers_cannot_override_it(clip):
    async with Stack("redact", start_padding_ms=250, end_padding_ms=40) as stack:
        async with connect(f"{stack.ws_url}?token={stack.token}&start_redaction_padding_ms=0&end_redaction_padding_ms=0") as ws:
            await ws.send("")
            async for _ in ws:
                pass
        query = stack.mock.state.queries[0]
        assert query["start_redaction_padding_ms"] == "250" and query["end_redaction_padding_ms"] == "40"
        assert query["api_key"] == "mock-key"


async def test_a_dead_webhook_does_not_stop_the_caller_getting_output(clip):
    async with Stack("redact", webhook_url="http://127.0.0.1:1/hook") as stack:
        result = await play(stack, clip)
        assert result.done and len(result.utterances) == 3
        kinds = [e["kind"] for e in stack.store.call(result.call_id)["events"]]
        assert kinds.count("sink_error") >= 3


async def test_caller_hanging_up_aborts_the_call_and_skips_the_llm(clip):
    async with Stack("redact") as stack:
        async with connect(f"{stack.ws_url}?token={stack.token}") as ws:
            await ws.recv()  # ready
            await ws.send(clip_path(clip).read_bytes()[:4096])
        for _ in range(50):
            calls = stack.store.calls()
            if calls and calls[0]["status"] != "running":
                break
            await asyncio.sleep(0.05)
        assert stack.store.calls()[0]["status"] == "aborted"
        assert not stack.capture.state.llm


async def test_audit_api_needs_the_token_and_holds_no_text(clip):
    async with Stack("redact") as stack:
        result = await stream_file(stack.ws_url, stack.token, clip_path(clip), duration_s=0.5, speed=1.0)
        async with httpx.AsyncClient(base_url=stack.http_url) as http:
            assert (await http.get("/api/calls")).status_code == 401
            assert (await http.get("/api/calls", params={"token": "nope"})).status_code == 401
            auth = {"Authorization": f"Bearer {stack.token}"}
            calls = (await http.get("/api/calls", headers=auth)).json()
            assert calls[0]["id"] == result.call_id
            detail = (await http.get(f"/api/calls/{result.call_id}", headers=auth)).json()
            assert (await http.get("/api/calls/missing", headers=auth)).status_code == 404
            stats = (await http.get("/api/stats", headers=auth)).json()
            health = (await http.get("/healthz")).json()
        assert stats["utterances"] == 3 and {"p50_ms", "p95_ms", "max_ms"} <= stats.keys()
        assert health == {"ok": True, "streams_in_use": 0, "max_streams": 3}
        utterances = [e for e in detail["events"] if e["kind"] == "utterance"]
        assert utterances[1]["tags"] == {"professional_license_number": 1}
        assert all("text" not in e for e in detail["events"])


async def test_lag_is_recorded_only_for_real_time_callers(clip):
    async with Stack("redact") as stack:
        await play(stack, clip)  # sped up: the client says realtime=false
        assert stack.store.lag_stats() == {"utterances": 0}
        await stream_file(stack.ws_url, stack.token, clip_path(clip), speed=1.0)  # no duration: also not real time
        assert stack.store.lag_stats() == {"utterances": 0}
        await stream_file(stack.ws_url, stack.token, clip_path(clip), duration_s=0.5, speed=1.0)
        assert stack.store.lag_stats()["utterances"] == 3


# ---- idle callers, limits, tokens, concurrency of sinks ---------------------


async def test_idle_callers_never_take_a_velma_slot(clip):
    async with Stack("redact", idle_timeout_s=1.0) as stack:
        idle = [await connect(f"{stack.ws_url}", additional_headers={"Authorization": f"Bearer {stack.token}"}) for _ in range(3)]
        try:
            await asyncio.sleep(0.3)
            assert stack.pool.in_use == 0 and stack.mock.state.connections == 0  # Velma not contacted, no slot held
            assert (await play(stack, clip)).done  # a real call is not blocked by three idle sockets
            for ws in idle:
                got = await messages(ws)
                assert got[0]["type"] == "ready" and got[-1] == {"type": "blocked", "reason": "idle"}
                assert ws.close_code == 4500
        finally:
            for ws in idle:
                await ws.close()
        assert all(c["reason"] in (None, "idle") for c in stack.store.calls())
        assert stack.pool.in_use == 0


async def test_a_caller_that_goes_quiet_mid_call_is_cut_off_and_frees_its_slot(clip):
    async with Stack("redact", idle_timeout_s=0.6) as stack:
        async with connect(stack.ws_url, additional_headers={"Authorization": f"Bearer {stack.token}"}) as ws:
            await ws.send(clip_path(clip).read_bytes()[:4096])  # some audio, then silence
            reasons = await messages(ws)
        assert reasons[-1] == {"type": "blocked", "reason": "idle"}
        assert stack.pool.in_use == 0


async def test_a_call_that_runs_too_long_is_stopped(clip):
    async with Stack("redact", max_call_s=0.8, idle_timeout_s=30.0) as stack:
        async with connect(stack.ws_url, additional_headers={"Authorization": f"Bearer {stack.token}"}) as ws:
            data = clip_path(clip).read_bytes()
            async def trickle():
                for i in range(0, len(data), 512):  # keeps the caller "active" so only the duration limit can fire
                    await ws.send(data[i : i + 512])
                    await asyncio.sleep(0.1)
            sender = asyncio.create_task(trickle())
            try:
                last = (await messages(ws))[-1]
            finally:
                sender.cancel()
        assert last == {"type": "blocked", "reason": "max_duration"}
        assert stack.pool.in_use == 0


async def test_text_other_than_the_end_marker_is_refused_not_ignored(clip):
    async with Stack("redact") as stack:
        async with connect(stack.ws_url, additional_headers={"Authorization": f"Bearer {stack.token}"}) as ws:
            await ws.send("hello?")
            last = (await messages(ws))[-1]
        assert last == {"type": "blocked", "reason": "bad_request"}


async def test_audio_beyond_the_byte_budget_is_refused_before_it_piles_up(clip):
    async with Stack("stall", max_buffered_bytes=256 * 1024, done_timeout_s=30.0) as stack:
        async with connect(stack.ws_url, additional_headers={"Authorization": f"Bearer {stack.token}"}, max_size=None) as ws:
            async def flood():
                try:
                    for _ in range(100):
                        await ws.send(b"\x00" * 32 * 1024)
                except Exception:
                    pass
            task = asyncio.create_task(flood())
            last = (await messages(ws))[-1]
            task.cancel()
        # either the byte budget or nothing at all drains the queue; the gateway must not buffer without limit
        assert last == {"type": "blocked", "reason": "backlog"}


async def test_the_token_is_accepted_as_a_bearer_header_and_for_browsers_as_a_query_parameter(clip):
    async with Stack("redact") as stack:
        header = await play(stack, clip)
        assert header.done
        async with connect(f"{stack.ws_url}?token={stack.token}") as ws:  # a browser cannot set headers
            await ws.send("")
            assert json.loads(await ws.recv())["type"] == "ready"
        with pytest.raises(InvalidStatus):
            await connect(f"{stack.ws_url}?token=wrong", additional_headers={"Authorization": "Bearer also-wrong"})


async def test_a_caller_hanging_up_leaves_no_traceback_in_the_server_log(clip):
    records = []
    handler = logging.Handler()
    handler.emit = lambda record: records.append(record)
    logger = logging.getLogger("uvicorn.error")
    logger.addHandler(handler)
    try:
        async with Stack("redact") as stack:
            async with connect(f"{stack.ws_url}", additional_headers={"Authorization": f"Bearer {stack.token}"}) as ws:
                await ws.recv()
                await ws.send(clip_path(clip).read_bytes()[:4096])
            for _ in range(50):
                calls = stack.store.calls()
                if calls and calls[0]["status"] != "running":
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
    finally:
        logger.removeHandler(handler)
    assert [r.getMessage() for r in records if r.levelno >= logging.ERROR] == []


async def test_a_slow_webhook_does_not_hold_up_the_caller(clip):
    async with Stack("redact") as stack:
        stack.capture.state.hook_delay = 0.5  # four posts, one after another, would take 2 s
        done_seen = []

        def note(message):
            if message.get("type") == "done":
                done_seen.append(len(stack.capture.state.webhooks))

        result = await stream_file(
            stack.ws_url, stack.token, clip_path(clip), duration_s=clip["duration_sec"], speed=FAST, on_message=note
        )
        assert result.done and len(result.utterances) == 3
        assert done_seen == [0]  # the caller had `done` while the webhook had accepted nothing yet
        assert len(stack.capture.state.webhooks) == 4  # and the queued posts still all went out before the call closed


async def test_a_failing_webhook_is_retried_and_the_receiver_sees_sequence_numbers(clip):
    async with Stack("redact") as stack:
        stack.capture.state.hook_failures = 2  # the first two posts get HTTP 503
        result = await play(stack, clip)
        await asyncio.sleep(0.3)
        bodies = [json.loads(h["body"]) for h in stack.capture.state.webhooks]
        assert [b["sequence"] for b in bodies if b["event"] == "utterance"] == [0, 1, 2]
        completed = [b for b in bodies if b["event"] == "call.completed"][0]
        assert completed["utterances"] == 3 and result.done


async def test_an_unexpected_error_is_labelled_internal_and_logged_without_traceback_or_key(clip, monkeypatch, caplog):
    from redaction_gateway import session

    async def boom(self):
        raise RuntimeError(f"cannot reach wss://x/y?api_key={self_key}")

    async with Stack("redact") as stack:
        self_key = stack.settings.velma_api_key
        monkeypatch.setattr(session.VelmaStream, "__aenter__", boom)
        caplog.set_level(logging.DEBUG)
        result = await play(stack, clip)
    assert result.blocked_reason == "internal"
    ours = [r for r in caplog.records if r.name.startswith("gateway.session")]
    assert ours and all(r.exc_info is None for r in ours)  # no traceback, which could carry the URL
    assert self_key not in " ".join(r.getMessage() for r in ours)


async def test_a_caller_trickling_one_byte_at_a_time_cannot_hold_a_slot(clip):
    async with Stack("redact", min_audio_bytes_per_s=200, rate_window_s=0.5, idle_timeout_s=30.0, max_call_s=60.0) as stack:
        async with connect(stack.ws_url, additional_headers={"Authorization": f"Bearer {stack.token}"}) as ws:
            async def trickle():
                try:
                    while True:
                        await ws.send(b"\x00")  # an idle timer never fires: something arrives every 0.1 s
                        await asyncio.sleep(0.1)
                except Exception:
                    pass
            task = asyncio.create_task(trickle())
            try:
                last = (await messages(ws))[-1]
            finally:
                task.cancel()
        assert last == {"type": "blocked", "reason": "slow_caller"}
        assert stack.pool.in_use == 0


async def test_the_data_rate_check_can_be_turned_off(clip):
    async with Stack("redact", min_audio_bytes_per_s=0, rate_window_s=0.3) as stack:
        async with connect(stack.ws_url, additional_headers={"Authorization": f"Bearer {stack.token}"}) as ws:
            for _ in range(8):
                await ws.send(b"\x00")
                await asyncio.sleep(0.1)
            await ws.send("")
            got = await messages(ws)
        assert got[-1]["type"] == "done"


async def test_a_caller_that_keeps_up_is_not_mistaken_for_a_slow_one(clip):
    async with Stack("redact", min_audio_bytes_per_s=200, rate_window_s=0.3) as stack:
        result = await stream_file(  # real time: about 10 KB/s for this clip
            stack.ws_url, stack.token, clip_path(clip), duration_s=1.0, speed=1.0
        )
        assert result.done and result.blocked_reason is None

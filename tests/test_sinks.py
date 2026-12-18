import json

import httpx
import pytest

from redaction_gateway.protocol import Clip, DoneOut, UtteranceOut
from redaction_gateway.sinks import WebhookSink, done_json, utterance_json


def utterance(text="Hi <pii:name></pii:name>.", clip=Clip(0, 1000), audio=b"mp3"):
    return UtteranceOut("u1", text, 0, 1000, 2, "en", clip, audio)


def test_utterance_json_has_exactly_the_whitelisted_fields():
    assert utterance_json(utterance()) == {
        "type": "utterance",
        "utterance": {
            "utterance_uuid": "u1", "text": "Hi <pii:name></pii:name>.", "start_ms": 0,
            "duration_ms": 1000, "speaker": 2, "language": "en",
        },
        "redacted_audio": {"start_ms": 0, "duration_ms": 1000},
    }  # fmt: skip
    assert utterance_json(utterance(clip=None, audio=None))["redacted_audio"] is None


def test_audio_bytes_never_enter_the_json():
    assert "mp3" not in json.dumps(utterance_json(utterance())) and "audio" not in utterance_json(utterance())["utterance"]


def test_done_json():
    assert done_json(DoneOut(5600, Clip(5000, 600), b"x")) == {
        "type": "done", "duration_ms": 5600, "trailing_redacted_audio": {"start_ms": 5000, "duration_ms": 600},
    }  # fmt: skip
    assert done_json(DoneOut(1, None, None))["trailing_redacted_audio"] is None


def webhook(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return WebhookSink("http://hook.test/x", "", client, 5.0, backoff_s=0.001, **kw)


async def test_webhook_retries_5xx_and_429_then_succeeds():
    codes = iter([503, 429, 200])
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["sequence"])
        return httpx.Response(next(codes))

    await webhook(handler, retries=2).handle("c", utterance())
    assert calls == [0, 0, 0]  # the same payload each time, same sequence number


async def test_webhook_gives_up_after_the_last_retry():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(500)

    with pytest.raises(httpx.HTTPStatusError):
        await webhook(handler, retries=2).handle("c", utterance())
    assert len(calls) == 3


async def test_webhook_does_not_retry_a_4xx_that_will_never_succeed():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(404)

    with pytest.raises(httpx.HTTPStatusError):
        await webhook(handler, retries=2).handle("c", utterance())
    assert len(calls) == 1


async def test_webhook_retries_network_errors():
    attempts = []

    def handler(request):
        attempts.append(1)
        if len(attempts) < 3:
            raise httpx.ConnectError("refused")
        return httpx.Response(200)

    await webhook(handler, retries=2).handle("c", utterance())
    assert len(attempts) == 3


async def test_sequence_numbers_let_a_receiver_spot_a_missing_utterance():
    seen, fail_next = [], [False, True, False]

    def handler(request):
        body = json.loads(request.content)
        if body["event"] == "utterance" and fail_next.pop(0):
            return httpx.Response(404)
        seen.append(body)
        return httpx.Response(200)

    sink = webhook(handler, retries=0)
    for _ in range(3):
        try:
            await sink.handle("c", utterance())
        except httpx.HTTPStatusError:
            pass
    await sink.finish("c", "completed", 99)
    assert [b["sequence"] for b in seen if b["event"] == "utterance"] == [0, 2]  # 1 never arrived
    assert seen[-1]["event"] == "call.completed" and seen[-1]["utterances"] == 3

"""A mock of Velma's streaming redaction endpoint for offline runs and tests.

It follows the documented protocol (frame pairing, ``done``, close codes) but it
does NOT analyse audio. It recognises a fixture clip by hashing the first
4096 bytes it receives and replies with a scripted redaction of that clip's
known text. The "redacted audio" is silence of the right length.

Scenarios: ``redact`` (clean), ``leak`` (one value left in the transcript, to
prove the leak tester fails), ``error``, ``drop``, ``credits``, ``auth``,
``capacity``, ``stall``, ``binary_orphan``, ``tag_content``, ``unknown_type``,
``missing_binary``.

Run standalone: ``python -m redaction_gateway.mock_velma --scenario redact``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path

from fastapi import FastAPI, WebSocket
from starlette.websockets import WebSocketDisconnect

from .velma import validate_audio_params

SCENARIOS = (
    "redact", "leak", "error", "drop", "credits", "auth", "capacity", "stall",
    "binary_orphan", "tag_content", "unknown_type", "missing_binary",
)  # fmt: skip
ENDPOINT = "/api/velma-2-pii-phi-redaction-streaming"


def fixtures_dir() -> Path:
    """The fixtures ship inside the package. FIXTURES_DIR points at another set."""
    return Path(os.environ.get("FIXTURES_DIR", Path(__file__).resolve().parent / "fixtures"))


def load_manifest(directory: Path | None = None) -> list[dict]:
    return json.loads(((directory or fixtures_dir()) / "manifest.json").read_text())


def tag_for(clip: dict) -> str:
    if clip["category"] == "Health Data":
        return "<phi></phi>"
    slug = re.sub(r"[^a-z0-9]+", "_", clip["entity_class"].lower()).strip("_")
    return f"<pii:{slug}></pii:{slug}>"


def script_utterances(clip: dict, scenario: str) -> list[dict]:
    """Split the clip's text into sentences, redact the planted value, spread them over the clip."""
    total_ms = int(clip["duration_sec"] * 1000)
    sentences = re.split(r"(?<=[.?!])\s+", clip["text"].strip())
    weights = [len(s) for s in sentences]
    out, cursor, leaked = [], 0, False
    for i, sentence in enumerate(sentences):
        end = total_ms if i == len(sentences) - 1 else cursor + round(total_ms * weights[i] / sum(weights))
        text = sentence
        if clip["value"] in text:
            if scenario == "leak" and not leaked:
                leaked = True
            else:
                text = text.replace(clip["value"], tag_for(clip))
        out.append({"text": text, "start_ms": cursor, "duration_ms": end - cursor})
        cursor = end
    return out


def create_mock_app(scenario: str = "redact", *, directory: Path | None = None) -> FastAPI:
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; choose from {', '.join(SCENARIOS)}")
    base = directory or fixtures_dir()
    clips = {c["head_sha256"]: c for c in load_manifest(base)}
    silence = (base / "silence-100ms.mp3").read_bytes()
    app = FastAPI(title=f"Mock Velma ({scenario})")
    app.state.connections = 0
    app.state.queries = []  # query string of every connection, for tests

    def silent_audio(duration_ms: int) -> bytes:
        return silence * max(1, round(duration_ms / 100))

    @app.websocket(ENDPOINT)
    async def redaction(ws: WebSocket) -> None:
        await ws.accept()
        app.state.connections += 1
        app.state.queries.append(dict(ws.query_params))
        if not ws.query_params.get("api_key"):
            await _fail(ws, 4001, "The api_key query parameter is missing or invalid")
            return
        try:
            validate_audio_params({k: ws.query_params.get(k, "") for k in ("audio_format", "sample_rate", "num_channels", "language")})
        except ValueError as exc:
            await _fail(ws, 1003, str(exc))
            return
        early = {"credits": (4029, "Insufficient credits"), "auth": (4004, "No access to this model"),
                 "capacity": (4030, "Concurrent request limit reached")}  # fmt: skip
        if scenario in early:
            await _fail(ws, *early[scenario])
            return

        received = bytearray()
        try:
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    return
                if message.get("bytes") is not None:
                    received += message["bytes"]
                elif message.get("text") == "":
                    break
        except WebSocketDisconnect:
            return

        clip = clips.get(hashlib.sha256(bytes(received[:4096])).hexdigest())
        if clip is None:
            clip = {"category": "General Information", "entity_class": "Name", "value": "Alex", "duration_sec": 2.0,
                    "text": "Hello there."}  # fmt: skip
        utterances = script_utterances(clip, scenario)
        total_ms = int(clip["duration_sec"] * 1000)

        for index, u in enumerate(utterances):
            if scenario == "stall" and index == 0:
                while (await ws.receive())["type"] != "websocket.disconnect":
                    pass
                return
            if scenario == "error" and index == 1:
                await ws.send_text(json.dumps({"type": "error", "error": "Internal server error"}))
                await ws.close(code=1011)
                return
            if scenario == "drop" and index == 1:
                await ws.close(code=1011)
                return
            body = {
                "type": "utterance",
                "utterance": {
                    "utterance_uuid": f"{clip.get('script_id', 'clip')}-{index}",
                    "text": u["text"],
                    "start_ms": u["start_ms"],
                    "duration_ms": u["duration_ms"],
                    "speaker": 1,
                    "language": "en",
                },
                "redacted_audio": {"start_ms": u["start_ms"], "duration_ms": u["duration_ms"]},
            }
            if scenario == "unknown_type" and index == 1:
                await ws.send_text(json.dumps({"type": "surprise", "text": clip["value"]}))
                continue
            if scenario == "tag_content" and index == 1:
                body["utterance"]["text"] = f"my number is <pii:id>{clip['value']}</pii:id>"
            if scenario == "binary_orphan" and index == 1:
                await ws.send_bytes(silent_audio(u["duration_ms"]))  # audio with no announcing frame
                continue
            await ws.send_text(json.dumps(body))
            if scenario == "missing_binary" and index == 1:
                continue  # announces audio, never sends it; next JSON frame breaks the pairing
            await ws.send_bytes(silent_audio(u["duration_ms"]))

        await ws.send_text(json.dumps({"type": "done", "duration_ms": total_ms, "trailing_redacted_audio": None}))
        await ws.close(code=1000)

    async def _fail(ws: WebSocket, code: int, message: str) -> None:
        await ws.send_text(json.dumps({"type": "error", "error": message}))
        await ws.close(code=code)

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Mock Velma PII/PHI redaction streaming server")
    parser.add_argument("--scenario", default="redact", choices=SCENARIOS)
    parser.add_argument("--port", type=int, default=9100)
    args = parser.parse_args()
    print(f"Mock Velma, scenario {args.scenario!r}, ws://127.0.0.1:{args.port}{ENDPOINT}")
    print("It returns scripted redactions for the fixture clips. It does not analyse audio.")
    uvicorn.run(create_mock_app(args.scenario), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

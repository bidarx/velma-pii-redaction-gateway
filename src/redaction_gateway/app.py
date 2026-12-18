"""HTTP and WebSocket surface: ``/ws`` for callers, ``/api/*`` for the audit log."""

from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket

from .config import Settings
from .session import Deps, run_call
from .sinks import FileSink, LLMSink, Sink, WebhookSink
from .store import Store
from .velma import StreamPool

log = logging.getLogger("gateway.app")

_CALLER_PARAMS = ("audio_format", "sample_rate", "num_channels", "language", "realtime")


def _token_ok(expected: str, given: str) -> bool:
    return bool(expected) and hmac.compare_digest(expected.encode(), given.encode())


def _bearer(headers) -> str:
    value = headers.get("authorization", "")
    return value[7:] if value.lower().startswith("bearer ") else ""


def create_app(settings: Settings) -> FastAPI:
    store = Store(settings.db_path)
    pool = StreamPool(settings.velma_max_streams, settings.capacity_wait_s)
    http = httpx.AsyncClient()

    def make_sinks() -> list[Sink]:
        sinks: list[Sink] = []
        if settings.out_dir:
            sinks.append(FileSink(settings.out_dir))
        if settings.webhook_url:
            sinks.append(
                WebhookSink(
                    settings.webhook_url,
                    settings.webhook_secret,
                    http,
                    settings.sink_timeout_s,
                    settings.webhook_retries,
                    settings.webhook_backoff_s,
                )
            )
        if settings.llm_base_url:
            sinks.append(
                LLMSink(
                    settings.llm_base_url,
                    settings.llm_api_key,
                    settings.llm_model,
                    settings.out_dir,
                    http,
                    settings.sink_timeout_s,
                )
            )
        return sinks

    deps = Deps(settings, store, pool, make_sinks)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await http.aclose()
        store.close()

    app = FastAPI(title="Velma PII redaction gateway", lifespan=lifespan)
    app.state.deps = deps

    def require_token(request: Request) -> None:
        given = request.query_params.get("token", "") or _bearer(request.headers)
        if not _token_ok(settings.gateway_token, given):
            raise HTTPException(status_code=401, detail="missing or wrong token")

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True, "streams_in_use": pool.in_use, "max_streams": pool.max_streams}

    @app.get("/api/calls")
    async def calls(request: Request, limit: int = 50) -> list[dict]:
        require_token(request)
        return store.calls(max(1, min(limit, 500)))

    @app.get("/api/calls/{call_id}")
    async def call(call_id: str, request: Request) -> dict:
        require_token(request)
        found = store.call(call_id)
        if found is None:
            raise HTTPException(status_code=404, detail="no such call")
        return found

    @app.get("/api/stats")
    async def stats(request: Request) -> dict:
        require_token(request)
        return store.lag_stats()

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        given = ws.query_params.get("token", "") or _bearer(ws.headers)
        if not _token_ok(settings.gateway_token, given):
            await ws.close(code=4401)
            return
        await ws.accept()
        await run_call(ws, deps, {k: ws.query_params.get(k, "") for k in _CALLER_PARAMS})

    return app

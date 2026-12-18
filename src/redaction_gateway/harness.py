"""Runs the gateway, a Velma stand-in and local webhook/LLM receivers in one event loop.

Used by the tests, ``gateway-replay`` and ``gateway-leaktest``. With ``live=True`` the
gateway talks to the real Velma API instead of the mock.
"""

from __future__ import annotations

import asyncio
import dataclasses
import shutil
import tempfile
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, Response

from .__main__ import uvicorn_options
from .app import create_app
from .config import Settings
from .logsetup import install_log_filters
from .mock_velma import ENDPOINT, create_mock_app
from .velma import VELMA_STREAM_URL


class Served:
    """An app on a free port. The options default to what a test receiver needs.

    The gateway itself is started with ``uvicorn_options(settings)``, exactly as ``main`` does, and every
    server gets the same log filters.
    """

    def __init__(self, app: FastAPI, **options):
        self.app = app
        config = uvicorn.Config(
            app,
            **{
                "host": "127.0.0.1",
                "port": 0,
                "log_level": "warning",
                "access_log": False,
                "ws_max_size": 256 * 1024,
                "timeout_graceful_shutdown": 2,
                **options,
            },
        )
        install_log_filters()
        self._server = uvicorn.Server(config)
        self._task: asyncio.Task | None = None
        self.port = 0

    async def start(self) -> "Served":
        self._task = asyncio.create_task(self._server.serve())
        while not self._server.started:
            if self._task.done():
                self._task.result()
                raise RuntimeError("server exited during startup")
            await asyncio.sleep(0.01)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self._server.should_exit = True
        if self._task:
            await self._task


def capture_app() -> FastAPI:
    """Stands in for a webhook receiver and an OpenAI-compatible LLM. Records what it is sent."""
    app = FastAPI()
    app.state.webhooks = []
    app.state.llm = []
    app.state.hook_delay = 0.0  # seconds each webhook call takes, to test slow receivers
    app.state.hook_failures = 0  # fail this many calls with HTTP 503 first, to test retries

    @app.post("/hook")
    async def hook(request: Request) -> Response:
        if app.state.hook_delay:
            await asyncio.sleep(app.state.hook_delay)
        if app.state.hook_failures > 0:
            app.state.hook_failures -= 1
            return Response(status_code=503)
        app.state.webhooks.append({"headers": dict(request.headers), "body": (await request.body()).decode()})
        return Response(content='{"ok": true}', media_type="application/json")

    @app.post("/v1/chat/completions")
    async def chat(request: Request) -> dict:
        body = await request.json()
        app.state.llm.append(body)
        lines = body["messages"][-1]["content"].count("\n") + 1
        return {"choices": [{"message": {"role": "assistant", "content": f"Summary of {lines} line(s)."}}]}

    return app


class Stack:
    """``async with Stack("redact") as stack`` gives ``stack.ws_url`` and ``stack.token``."""

    def __init__(
        self,
        scenario: str = "redact",
        *,
        live_api_key: str | None = None,
        with_webhook: bool = True,
        with_llm: bool = True,
        keep_dir: Path | None = None,
        **overrides,
    ):
        self.scenario = scenario
        self.live_api_key = live_api_key
        self._with_webhook = with_webhook
        self._with_llm = with_llm
        self._keep_dir = keep_dir
        self._overrides = overrides
        self._servers: list[Served] = []

    async def __aenter__(self) -> "Stack":
        self.dir = self._keep_dir or Path(tempfile.mkdtemp(prefix="gateway-"))
        self.dir.mkdir(parents=True, exist_ok=True)
        self.capture = capture_app()
        capture = await Served(self.capture).start()
        self._servers.append(capture)

        if self.live_api_key:
            velma_url, api_key = VELMA_STREAM_URL, self.live_api_key
            self.mock = None
        else:
            self.mock = create_mock_app(self.scenario)
            mock = await Served(self.mock).start()
            self._servers.append(mock)
            velma_url, api_key = f"ws://127.0.0.1:{mock.port}{ENDPOINT}", "mock-key"

        base = f"http://127.0.0.1:{capture.port}"
        self.settings = Settings(
            velma_api_key=api_key,
            velma_url=velma_url,
            capacity_wait_s=0.3,
            done_timeout_s=2.0,
            webhook_backoff_s=0.01,
            gateway_token="test-token",
            out_dir=str(self.dir / "out"),
            webhook_url=f"{base}/hook" if self._with_webhook else "",
            webhook_secret="hook-secret" if self._with_webhook else "",
            llm_base_url=f"{base}/v1" if self._with_llm else "",
            llm_api_key="llm-key" if self._with_llm else "",
            llm_model="test-model" if self._with_llm else "",
            db_path=str(self.dir / "gateway.db"),
        )
        self.settings = dataclasses.replace(self.settings, **self._overrides)
        self.app = create_app(self.settings)
        gateway = await Served(
            self.app, **{**uvicorn_options(self.settings), "host": "127.0.0.1", "port": 0, "timeout_graceful_shutdown": 2}
        ).start()
        self._servers.append(gateway)
        self.ws_url = f"ws://127.0.0.1:{gateway.port}/ws"
        self.http_url = f"http://127.0.0.1:{gateway.port}"
        self.token = self.settings.gateway_token
        return self

    async def __aexit__(self, *exc_info) -> None:
        for server in reversed(self._servers):
            await server.stop()
        if self._keep_dir is None:
            shutil.rmtree(self.dir, ignore_errors=True)

    @property
    def pool(self):
        return self.app.state.deps.pool

    @property
    def store(self):
        return self.app.state.deps.store

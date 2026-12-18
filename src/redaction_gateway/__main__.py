"""Run the gateway: ``redaction-gateway`` or ``python -m redaction_gateway``."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import uvicorn

from .app import create_app
from .config import ConfigError, Settings
from .logsetup import install_log_filters


def _parse_dotenv_value(raw: str) -> str:
    """Quoted values keep everything inside the quotes. Unquoted values end at a ``#`` that follows a space."""
    raw = raw.strip()
    if raw[:1] in ("'", '"'):
        end = raw.find(raw[0], 1)
        if end != -1:
            return raw[1:end]
        return raw[1:]
    for index, char in enumerate(raw):
        if char == "#" and (index == 0 or raw[index - 1] in " \t"):
            return raw[:index].rstrip()
    return raw


def load_dotenv(path: Path) -> None:
    """Minimal .env reader. Real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        name, _, value = line.partition("=")
        os.environ.setdefault(name.strip(), _parse_dotenv_value(value))


def banner(settings: Settings) -> list[str]:
    """Startup lines. The token is printed only when the gateway generated it."""
    outputs = [name for name, on in (
        ("files in " + settings.out_dir, settings.out_dir),
        ("webhook", settings.webhook_url),
        ("LLM hand-off", settings.llm_base_url),
    ) if on]  # fmt: skip
    token = (
        f"{settings.gateway_token}  (generated: set GATEWAY_TOKEN to keep one)"
        if settings.token_generated
        else "set by GATEWAY_TOKEN"
    )
    return [
        f"Callers connect to : ws://{settings.host}:{settings.port}/ws   (header Authorization: Bearer <token>)",
        f"Gateway token      : {token}",
        f"Outputs            : caller echo{''.join(', ' + o for o in outputs)}",
        "Fail closed        : any Velma error, protocol surprise, stall or idle caller stops all output for that call",
    ]


def uvicorn_options(settings: Settings) -> dict:
    """The access log is off, and ``install_log_filters`` covers the rest of what uvicorn logs."""
    return {
        "host": settings.host,
        "port": settings.port,
        "log_level": settings.log_level,
        "access_log": False,
        "ws_max_size": settings.max_message_bytes,
        "proxy_headers": True,
    }


def build_server(settings: Settings, **overrides) -> uvicorn.Server:
    """The server ``main`` runs. The tests and ``gateway-leaktest`` build theirs the same way."""
    config = uvicorn.Config(create_app(settings), **{**uvicorn_options(settings), **overrides})
    install_log_filters()  # after Config: its constructor configures uvicorn's loggers
    return uvicorn.Server(config)


def main() -> None:
    load_dotenv(Path(".env"))
    try:
        settings = Settings.from_env(os.environ)
    except ConfigError as exc:
        print("Configuration problems:", file=sys.stderr)
        for line in str(exc).splitlines():
            print(f"  - {line}", file=sys.stderr)
        print("Copy .env.example to .env and fill it in.", file=sys.stderr)
        raise SystemExit(2)

    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for line in banner(settings):
        print(line)
    build_server(settings).run()


if __name__ == "__main__":
    main()

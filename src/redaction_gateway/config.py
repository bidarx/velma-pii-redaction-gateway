"""All settings, read from environment variables. See .env.example."""

from __future__ import annotations

import math
import secrets
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlsplit

from .velma import VELMA_STREAM_URL

LOG_LEVELS = ("debug", "info", "warning", "error", "critical")
MIN_TOKEN_LENGTH = 16
MESSAGE_LIMIT_BYTES = 256 * 1024  # the WebSocket message size the server accepts from callers


class ConfigError(ValueError):
    """Raised with every problem found, one per line."""


@dataclass(frozen=True)
class Settings:
    # Velma
    velma_api_key: str
    velma_url: str = VELMA_STREAM_URL
    # Velma's default is 3 concurrent connections per model. Raise it only after
    # Modulate raises the cap on your key.
    velma_max_streams: int = 3
    velma_connect_timeout_s: float = 10.0
    capacity_wait_s: float = 1.0
    # After the caller's audio ends, Velma has this long to send "done".
    done_timeout_s: float = 20.0

    # Call limits. A call that breaks one is blocked, and its Velma slot is freed.
    # No caller audio for this long, before or during the call: the call is idle.
    idle_timeout_s: float = 30.0
    max_call_s: float = 3600.0
    # A caller must keep sending at least this many bytes per second, measured over each window
    # of ``rate_window_s``. A trickle of one byte every 0.4 s would otherwise keep a call (and a
    # Velma slot) alive for ``max_call_s``. 0 turns the check off.
    min_audio_bytes_per_s: int = 200
    rate_window_s: float = 10.0
    # Audio held while Velma connects or lags, in bytes (not chunks: callers choose the chunk size).
    max_buffered_bytes: int = 8 * 1024 * 1024

    # Redaction policy (server side only, callers cannot change it)
    start_padding_ms: int = 100
    end_padding_ms: int = 0
    speaker_diarization: bool = True

    # Callers
    gateway_token: str = ""
    token_generated: bool = False
    max_message_bytes: int = MESSAGE_LIMIT_BYTES

    # Sinks (empty = off)
    out_dir: str = "out"
    webhook_url: str = ""
    webhook_secret: str = ""
    webhook_retries: int = 2
    webhook_backoff_s: float = 0.5
    sink_timeout_s: float = 10.0
    # At the end of a call, sinks have this long to finish their queued output.
    drain_timeout_s: float = 30.0
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""

    # Service
    host: str = "127.0.0.1"
    port: int = 8080
    db_path: str = "gateway.db"
    log_level: str = "info"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        problems: list[str] = []

        def text(name: str, default: str = "") -> str:
            return env.get(name, default).strip()

        def num(name: str, default, cast, *, ge=None, gt=None, le=None):
            raw = text(name)
            if not raw:
                return default
            try:
                value = cast(raw)
            except ValueError:
                problems.append(f"{name}={raw!r} is not a valid {cast.__name__}")
                return default
            if cast is float and not math.isfinite(value):
                problems.append(f"{name}={raw!r} must be a finite number")
                return default
            if ge is not None and value < ge:
                problems.append(f"{name} must be at least {ge}")
            if gt is not None and value <= gt:
                problems.append(f"{name} must be greater than {gt}")
            if le is not None and value > le:
                problems.append(f"{name} must be at most {le}")
            return value

        api_key = text("VELMA_API_KEY")
        if not api_key:
            problems.append("VELMA_API_KEY is not set")

        velma_url = text("VELMA_STREAM_URL", VELMA_STREAM_URL)
        parts = urlsplit(velma_url)
        if parts.scheme not in ("ws", "wss") or not parts.netloc:
            problems.append("VELMA_STREAM_URL must be a ws:// or wss:// URL")

        flag = text("SPEAKER_DIARIZATION", "true").lower()
        if flag not in ("true", "false"):
            problems.append("SPEAKER_DIARIZATION must be true or false")

        out_dir = text("OUT_DIR", "out")
        llm_base_url = text("LLM_BASE_URL")
        llm_model = text("LLM_MODEL")
        if llm_base_url and not llm_model:
            problems.append("LLM_MODEL is not set (needed with LLM_BASE_URL)")
        if llm_base_url and not out_dir:
            problems.append("OUT_DIR is not set (the LLM summary is written there)")
        webhook_url = text("WEBHOOK_URL")
        if webhook_url and not webhook_url.startswith(("https://", "http://")):
            problems.append("WEBHOOK_URL must start with https:// or http://")

        if "HOST" in env and not text("HOST"):
            problems.append("HOST must not be empty (use 127.0.0.1, or 0.0.0.0 to listen on every interface)")
        log_level = text("LOG_LEVEL", "info").lower()
        if log_level not in LOG_LEVELS:
            problems.append(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")
            log_level = "info"

        token = text("GATEWAY_TOKEN")
        if token and len(token) < MIN_TOKEN_LENGTH:
            problems.append(
                f"GATEWAY_TOKEN must be at least {MIN_TOKEN_LENGTH} characters. "
                "Make one with: python -c \"import secrets; print(secrets.token_urlsafe(24))\""
            )
        settings = cls(
            velma_api_key=api_key,
            velma_url=velma_url,
            velma_max_streams=num("VELMA_MAX_STREAMS", 3, int, ge=1, le=1000),
            velma_connect_timeout_s=num("VELMA_CONNECT_TIMEOUT_SECONDS", 10.0, float, gt=0),
            capacity_wait_s=num("CAPACITY_WAIT_SECONDS", 1.0, float, ge=0),
            done_timeout_s=num("DONE_TIMEOUT_SECONDS", 20.0, float, gt=0),
            idle_timeout_s=num("IDLE_TIMEOUT_SECONDS", 30.0, float, gt=0),
            max_call_s=num("MAX_CALL_SECONDS", 3600.0, float, gt=0),
            min_audio_bytes_per_s=num("MIN_AUDIO_BYTES_PER_SECOND", 200, int, ge=0, le=1_000_000),
            rate_window_s=num("RATE_WINDOW_SECONDS", 10.0, float, gt=0),
            # At least one whole message, or a single legal frame would be refused as a backlog.
            max_buffered_bytes=num("MAX_BUFFERED_BYTES", 8 * 1024 * 1024, int, ge=MESSAGE_LIMIT_BYTES, le=256 * 1024 * 1024),
            start_padding_ms=num("START_REDACTION_PADDING_MS", 100, int, ge=0, le=5000),
            end_padding_ms=num("END_REDACTION_PADDING_MS", 0, int, ge=0, le=5000),
            speaker_diarization=flag != "false",
            gateway_token=token or secrets.token_urlsafe(18),
            token_generated=not token,
            out_dir=out_dir,
            webhook_url=webhook_url,
            webhook_secret=text("WEBHOOK_SECRET"),
            webhook_retries=num("WEBHOOK_RETRIES", 2, int, ge=0, le=5),
            sink_timeout_s=num("SINK_TIMEOUT_SECONDS", 10.0, float, gt=0),
            drain_timeout_s=num("DRAIN_TIMEOUT_SECONDS", 30.0, float, gt=0),
            llm_base_url=llm_base_url.rstrip("/"),
            llm_api_key=text("LLM_API_KEY"),
            llm_model=llm_model,
            host=text("HOST", "127.0.0.1"),
            port=num("PORT", 8080, int, ge=1, le=65535),
            db_path=text("DB_PATH", "gateway.db"),
            log_level=log_level,
        )
        if problems:
            raise ConfigError("\n".join(problems))
        return settings

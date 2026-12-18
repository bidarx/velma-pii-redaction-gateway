"""Failure kinds. Every one of them ends the call the same way: output stops (fail closed)."""

from __future__ import annotations

from enum import Enum


class FailureKind(str, Enum):
    VELMA_UNAVAILABLE = "velma_unavailable"  # connect failed, handshake refused (any HTTP status), stream dropped, close 1011
    VELMA_AUTH = "velma_auth"  # close 4001, 4003, 4004
    VELMA_CREDITS = "velma_credits"  # close 4029, 4031
    VELMA_CAPACITY = "velma_capacity"  # close 4030, or no free local stream slot
    VELMA_ERROR = "velma_error"  # Velma sent an error message
    BAD_AUDIO = "bad_audio"  # close 1003, or invalid audio parameters
    PROTOCOL = "protocol"  # Velma sent something this gateway cannot pair or trust
    STALL = "stall"  # no done message after the audio ended
    BACKLOG = "backlog"  # audio piled up faster than Velma took it
    IDLE = "idle"  # the caller sent no audio for IDLE_TIMEOUT_SECONDS
    MAX_DURATION = "max_duration"  # the call ran past MAX_CALL_SECONDS
    SLOW_CALLER = "slow_caller"  # audio arrived below MIN_AUDIO_BYTES_PER_SECOND
    BAD_REQUEST = "bad_request"  # the caller sent something other than audio or the end marker
    INTERNAL = "internal"  # a bug in the gateway itself


class GatewayError(Exception):
    """A failure that trips the guard."""

    def __init__(self, kind: FailureKind, message: str):
        super().__init__(message)
        self.kind = kind


class ClientGone(Exception):
    """The caller's WebSocket closed."""

"""Pairing of Velma's streaming redaction messages. Pure code, no I/O.

Protocol (docs.modulate.ai/api-reference/redaction/streaming):

* An ``utterance`` JSON frame is followed by one binary MP3 frame **only when**
  ``redacted_audio`` is not null.
* ``done`` is followed by one binary MP3 frame **only when**
  ``trailing_redacted_audio`` is not null.
* ``error`` is never followed by a binary frame and the stream closes after it.

The parser emits an event only once its binary frame (if any) has arrived, so a
downstream sink never sees a transcript without the audio that belongs to it.
Anything that does not fit the rules raises :class:`ProtocolViolation`. The
gateway treats that as a failure and stops all output.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, replace


class ProtocolViolation(Exception):
    """Velma sent something the gateway cannot pair or cannot trust."""


@dataclass(frozen=True)
class Clip:
    start_ms: int
    duration_ms: int

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.duration_ms


@dataclass(frozen=True)
class UtteranceOut:
    uuid: str
    text: str
    start_ms: int
    duration_ms: int
    speaker: int
    language: str
    clip: Clip | None
    audio: bytes | None

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.duration_ms


@dataclass(frozen=True)
class DoneOut:
    duration_ms: int
    trailing: Clip | None
    audio: bytes | None


@dataclass(frozen=True)
class ErrorOut:
    message: str


Event = UtteranceOut | DoneOut | ErrorOut

# Empty marker tags: <pii:name></pii:name> and <phi></phi>.
# The category is whatever Velma names the entity type. Its docs give no list, so the pattern accepts any
# run of characters that cannot break out of the tag: live Velma has returned professional_license,
# account_balance, firstname, lastname and beneficiary. A category the pattern rejected would block every
# call that contains it.
_CATEGORY = r"[^\s<>/]+"
_PII_TAG = re.compile(rf"<pii:({_CATEGORY})>(.*?)</pii:\1>", re.S)
_PHI_TAG = re.compile(r"<phi>(.*?)</phi>", re.S)


def tag_counts(text: str) -> dict[str, int]:
    """Count redaction tags by category. Health information is counted as ``phi``."""
    counts: Counter[str] = Counter()
    for match in _PII_TAG.finditer(text):
        counts[match.group(1)] += 1
    counts["phi"] += len(_PHI_TAG.findall(text))
    return {name: n for name, n in sorted(counts.items()) if n}


# A valid marker is exactly <pii:category></pii:category> or <phi></phi>, nothing but whitespace between.
_EMPTY_PII = re.compile(rf"<pii:({_CATEGORY})>\s*</pii:\1>")
_EMPTY_PHI = re.compile(r"<phi>\s*</phi>")
_TAG_FRAGMENT = re.compile(r"<\s*/?\s*(?:pii|phi)|</\s*p", re.I)


def _check_tags_are_empty(text: str) -> None:
    """Fail closed on any tag that is not exactly an empty marker.

    Valid empty markers are removed first. If any ``<pii``, ``<phi`` or ``</p`` fragment is
    left, it was malformed (unclosed, mismatched, upper case, self-closing, padded) or
    carried content, and a sensitive value may be sitting next to it.
    """
    stripped = _EMPTY_PHI.sub("", _EMPTY_PII.sub("", text))
    if _TAG_FRAGMENT.search(stripped):
        raise ProtocolViolation("a redaction tag is malformed or carries content")


def _int(obj: dict, key: str) -> int:
    value = obj.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProtocolViolation(f"{key} is not a non-negative integer")
    return value


def _clip(obj: object) -> Clip | None:
    if obj is None:
        return None
    if not isinstance(obj, dict):
        raise ProtocolViolation("audio window is not an object")
    return Clip(_int(obj, "start_ms"), _int(obj, "duration_ms"))


class Pairing:
    """Feed it every frame from Velma, in order."""

    def __init__(self) -> None:
        self._pending: UtteranceOut | DoneOut | None = None
        self.finished = False

    def text(self, raw: str) -> list[Event]:
        if self.finished:
            raise ProtocolViolation("message after done")
        if self._pending is not None:
            raise ProtocolViolation("expected a binary audio frame, got a text frame")
        try:
            message = json.loads(raw)
        except ValueError:
            raise ProtocolViolation("text frame is not JSON") from None
        if not isinstance(message, dict):
            raise ProtocolViolation("text frame is not a JSON object")

        kind = message.get("type")
        if kind == "utterance":
            body = message.get("utterance")
            if not isinstance(body, dict):
                raise ProtocolViolation("utterance is missing")
            text, uuid, language = body.get("text"), body.get("utterance_uuid"), body.get("language")
            if not isinstance(text, str) or not isinstance(uuid, str) or not isinstance(language, str):
                raise ProtocolViolation("utterance fields have the wrong type")
            _check_tags_are_empty(text)
            event = UtteranceOut(
                uuid=uuid,
                text=text,
                start_ms=_int(body, "start_ms"),
                duration_ms=_int(body, "duration_ms"),
                speaker=_int(body, "speaker"),
                language=language,
                clip=_clip(message.get("redacted_audio")),
                audio=None,
            )
            return self._after_json(event, event.clip)
        if kind == "done":
            done = DoneOut(_int(message, "duration_ms"), _clip(message.get("trailing_redacted_audio")), None)
            return self._after_json(done, done.trailing)
        if kind == "error":
            error = message.get("error")
            return [ErrorOut(error if isinstance(error, str) else "")]
        raise ProtocolViolation(f"unknown message type {str(kind)[:40]!r}")

    def binary(self, data: bytes) -> list[Event]:
        if self._pending is None:
            raise ProtocolViolation("binary frame with no announced audio")
        if not data:
            raise ProtocolViolation("empty binary frame")
        pending, self._pending = self._pending, None
        if isinstance(pending, DoneOut):
            self.finished = True
            return [DoneOut(pending.duration_ms, pending.trailing, data)]
        return [replace(pending, audio=data)]

    def _after_json(self, event: UtteranceOut | DoneOut, clip: Clip | None) -> list[Event]:
        if clip is not None:
            self._pending = event
            return []
        if isinstance(event, DoneOut):
            self.finished = True
        return [event]

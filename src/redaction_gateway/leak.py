"""Leak detection: does a known sensitive value appear anywhere it should not?"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from .velma import VELMA_BATCH_STT_URL

_ALNUM = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[str]:
    return _ALNUM.findall(text.lower())


def _squash(text: str) -> str:
    return "".join(_tokens(text))


def _digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


def distinctive_tokens(script: str, value: str) -> set[str]:
    """Names and identifiers in ``value`` that the rest of the script does not use.

    Only capitalised words and words with digits count. Plain lowercase words such as
    ``spouse`` are context a redactor may reasonably leave, and number fragments such as
    ``340`` from ``$18,340.22`` match unrelated digits (the digit-run rule covers numbers).
    """
    others = set(_tokens(script.replace(value, " ")))
    out = set()
    for word in re.findall(r"[A-Za-z0-9]+", value):
        token = word.lower()
        if token in others or len(token) < 3:
            continue
        if token.isdigit():
            if len(token) >= 4:
                out.add(token)
        elif word[0].isupper() or any(c.isdigit() for c in word):
            out.add(token)
    return out


def find_leak(haystack: str, script: str, value: str) -> str | None:
    """Why ``haystack`` contains ``value`` (whole, as digits, or one distinctive word), or None.

    Case, spacing and punctuation are ignored, so ``RN 448291`` and ``rn-448291`` both match
    ``RN-448291``.
    """
    squashed_value = _squash(value)
    if squashed_value and squashed_value in _squash(haystack):
        return "the whole value"
    digits = _digits(value)
    if len(digits) >= 4 and digits in _digits(haystack):
        return f"its digits ({digits})"
    present = set(_tokens(haystack))
    for token in sorted(distinctive_tokens(script, value)):
        if token in present:
            return f"the word {token!r}"
    return None


@dataclass
class Leak:
    clip: str
    surface: str
    how: str


async def transcribe(api_key: str, mp3: bytes, client: httpx.AsyncClient, url: str = VELMA_BATCH_STT_URL) -> str:
    """Velma batch transcription of redacted audio, to look for a value that was spoken but not silenced."""
    response = await client.post(
        url,
        headers={"X-API-Key": api_key},
        files={"upload_file": ("redacted.mp3", mp3, "audio/mpeg")},
        timeout=120,
    )
    response.raise_for_status()
    return str(response.json()["text"])

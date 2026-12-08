"""Pitch accent of Japanese text, estimated by a VOICEVOX engine (which uses OpenJTalk's dictionary).

The result is an estimate of standard (Tokyo) accent, not a verified accent dictionary.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass

import httpx

from japanese_ai.core import errors
from japanese_ai.core.errors import AppError

SPEAKER = 2  # accent estimation does not depend on the voice, but the API requires one
CACHE_SIZE = 512


@dataclass(frozen=True)
class Mora:
    kana: str
    high: bool


@dataclass(frozen=True)
class Phrase:
    moras: list[Mora]
    #: Index of the mora after which the pitch falls, counted from 1; None when it stays up.
    drop: int | None


def pattern(kana: list[str], accent: int) -> Phrase:
    """High/low of each mora: in Tokyo accent the first two differ and the pitch falls once at most."""
    moras = [
        Mora(text, high=(position == 1 if accent == 1 else 1 < position <= accent))
        for position, text in enumerate(kana, start=1)
    ]
    # An accent on the last mora of the phrase has nothing after it to fall to.
    return Phrase(moras=moras, drop=accent if 0 < accent < len(kana) else None)


class AccentEngine:
    def __init__(
        self, base_url: str, *, timeout_seconds: float, transport: httpx.AsyncBaseTransport | None = None
    ):
        self._client = (
            httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_seconds, transport=transport)
            if base_url
            else None
        )
        self._cache: OrderedDict[str, list[Phrase]] = OrderedDict()

    async def phrases(self, text: str) -> list[Phrase]:
        if self._client is None:
            raise AppError(errors.FEATURE_DISABLED, "Pitch accent is not configured.", 503)
        if text in self._cache:
            self._cache.move_to_end(text)
            return self._cache[text]
        try:
            response = await self._client.post("/accent_phrases", params={"text": text, "speaker": SPEAKER})
            response.raise_for_status()
            result = [
                pattern([mora["text"] for mora in item["moras"]], int(item["accent"]))
                for item in response.json()
            ]
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as error:
            raise AppError(
                errors.PROVIDER_UNAVAILABLE, "The pitch accent engine did not answer.", 503
            ) from error
        self._cache[text] = result
        if len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)
        return result

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

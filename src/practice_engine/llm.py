"""The one place that talks to a language model (Claude or Gemini). Routes depend on the ``Llm`` protocol so tests can swap in a fake."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Literal, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from practice_engine.errors import EngineError

log = logging.getLogger("practice_engine.llm")
T = TypeVar("T", bound=BaseModel)
Effort = Literal["low", "medium", "high"]
Messages = list[dict[str, str]]


class Llm(Protocol):
    async def parse(
        self, *, model: str, system: str, messages: Messages, output: type[T], max_tokens: int, effort: Effort
    ) -> T: ...

    def stream(
        self, *, model: str, system: str, messages: Messages, max_tokens: int, effort: Effort
    ) -> AsyncIterator[str]: ...


class ClaudeLlm:
    def __init__(self, timeout: float) -> None:
        import anthropic

        # Credentials come from ANTHROPIC_API_KEY (or an `ant auth login` profile); the SDK retries transient errors.
        self._anthropic = anthropic
        self._client = anthropic.AsyncAnthropic(timeout=timeout)

    async def parse(
        self, *, model: str, system: str, messages: Messages, output: type[T], max_tokens: int, effort: Effort
    ) -> T:
        try:
            response = await self._client.messages.parse(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                output_format=output,
                output_config={"effort": effort},
            )
        except self._anthropic.APIError as error:
            log.warning("claude request failed: %s", error)
            raise EngineError("Claude request failed") from error
        except ValidationError as error:
            # A refusal or a cut-off reply is not valid JSON, and the SDK raises before stop_reason can be read.
            log.warning("claude answer was not valid for %s: %s", output.__name__, error.error_count())
            raise EngineError("Claude's answer could not be parsed") from error
        log.info("%s in=%s out=%s", model, response.usage.input_tokens, response.usage.output_tokens)
        if response.stop_reason == "refusal" or response.parsed_output is None:
            raise EngineError(f"No usable answer (stop_reason={response.stop_reason})")
        return response.parsed_output

    async def stream(
        self, *, model: str, system: str, messages: Messages, max_tokens: int, effort: Effort
    ) -> AsyncIterator[str]:
        try:
            async with self._client.messages.stream(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                output_config={"effort": effort},
            ) as stream:
                async for text in stream.text_stream:
                    yield text
                final: Any = await stream.get_final_message()
            log.info("%s in=%s out=%s", model, final.usage.input_tokens, final.usage.output_tokens)
            if final.stop_reason == "refusal":
                raise EngineError("Claude declined to answer")
        except self._anthropic.APIError as error:
            log.warning("claude stream failed: %s", error)
            raise EngineError("Claude request failed") from error


GEMINI_ROOT = "https://generativelanguage.googleapis.com/v1beta"
# Gemini answers 503 now and then when it is busy; these are worth another try (the Anthropic SDK does the same).
RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_DELAYS = (0.8, 2.0, 4.0)


class GeminiLlm:
    """The same two calls against the Gemini API over plain HTTPS (the key is ``GEMINI_API_KEY``)."""

    def __init__(
        self, timeout: float, api_key: str, root: str = GEMINI_ROOT, delays: tuple[float, ...] = RETRY_DELAYS
    ) -> None:
        self._root = root.rstrip("/")
        self._delays = delays
        self._client = httpx.AsyncClient(timeout=timeout, headers={"x-goog-api-key": api_key})

    @staticmethod
    def _body(system: str, messages: Messages, max_tokens: int, config: dict[str, Any]) -> dict[str, Any]:
        contents = [
            {
                "role": "model" if message["role"] == "assistant" else "user",
                "parts": [{"text": message["content"]}],
            }
            for message in messages
        ]
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens, **config},
        }

    @staticmethod
    def _text(data: dict[str, Any]) -> str:
        candidates = data.get("candidates") or []
        if not candidates:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise EngineError(f"No usable answer (Gemini: {reason})")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        return "".join(part.get("text", "") for part in parts if not part.get("thought"))

    async def _post(self, url: str, body: dict[str, Any]) -> httpx.Response:
        for delay in (*self._delays, None):
            try:
                response = await self._client.post(url, json=body)
                if response.status_code in RETRY_STATUS and delay is not None:
                    log.info("gemini answered %s, retrying in %.1fs", response.status_code, delay)
                    await asyncio.sleep(delay)
                    continue
                response.raise_for_status()
                return response
            except (httpx.TimeoutException, httpx.TransportError):
                if delay is None:
                    raise
                await asyncio.sleep(delay)
        raise httpx.TransportError("unreachable")  # pragma: no cover

    async def parse(
        self, *, model: str, system: str, messages: Messages, output: type[T], max_tokens: int, effort: Effort
    ) -> T:
        body = self._body(
            system,
            messages,
            max_tokens,
            {"responseMimeType": "application/json", "responseJsonSchema": output.model_json_schema()},
        )
        try:
            response = await self._post(f"{self._root}/models/{model}:generateContent", body)
            data = response.json()
        except httpx.HTTPError as error:
            log.warning("gemini request failed: %s", error)
            raise EngineError("Gemini request failed") from error
        text = self._text(data)
        usage = data.get("usageMetadata") or {}
        log.info("%s in=%s out=%s", model, usage.get("promptTokenCount"), usage.get("candidatesTokenCount"))
        try:
            return output.model_validate_json(text)
        except ValidationError as error:
            finish = (data["candidates"][0] or {}).get("finishReason")
            log.warning(
                "gemini answer was not valid for %s: %s (finish=%s)",
                output.__name__,
                error.error_count(),
                finish,
            )
            raise EngineError("Gemini's answer could not be parsed") from error

    async def stream(
        self, *, model: str, system: str, messages: Messages, max_tokens: int, effort: Effort
    ) -> AsyncIterator[str]:
        body = self._body(system, messages, max_tokens, {})
        url = f"{self._root}/models/{model}:streamGenerateContent?alt=sse"
        try:
            async with self._client.stream("POST", url, json=body) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload:
                        continue
                    text = self._text(json.loads(payload))
                    if text:
                        yield text
        except httpx.HTTPError as error:
            log.warning("gemini stream failed: %s", error)
            raise EngineError("Gemini request failed") from error


def build_llm(provider: str, timeout: float) -> Llm:
    """The model client for ``PE_PROVIDER`` (``claude`` by default, or ``gemini``)."""
    if provider == "gemini":
        import os

        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        return GeminiLlm(timeout, key)
    return ClaudeLlm(timeout)

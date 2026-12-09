"""The one place that talks to Claude. Routes depend on the ``Llm`` protocol so tests can swap in a fake."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any, Literal, Protocol, TypeVar

import anthropic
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
        # Credentials come from ANTHROPIC_API_KEY (or an `ant auth login` profile); the SDK retries transient errors.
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
        except anthropic.APIError as error:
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
        except anthropic.APIError as error:
            log.warning("claude stream failed: %s", error)
            raise EngineError("Claude request failed") from error

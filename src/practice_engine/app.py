"""HTTP surface: the routes the MiraiGo backend's PracticeToolsController forwards to."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from practice_engine import tasks
from practice_engine.config import Settings, get_settings
from practice_engine.errors import EngineError
from practice_engine.llm import Llm, build_llm
from practice_engine.schemas import (
    AnnotateRequest,
    ChatRequest,
    CorrectionRequest,
    GrammarRequest,
    ReadingRequest,
    WordRequest,
)

log = logging.getLogger("practice_engine")
SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}


def create_app(llm: Llm | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    llm = llm or build_llm(settings.provider, settings.request_timeout_seconds)
    gate = asyncio.Semaphore(settings.max_concurrency)
    app = FastAPI(title="MiraiGo practice engine", docs_url=None, redoc_url=None)

    @app.exception_handler(EngineError)
    async def engine_error(_: Request, error: EngineError) -> JSONResponse:
        log.warning("engine error: %s", error)
        return JSONResponse({"detail": "Practice engine could not produce an answer"}, status_code=503)

    async def run[B](work: Callable[[Llm, Settings, B], Awaitable[dict]], body: B) -> dict:
        async with gate:
            return await work(llm, settings, body)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post("/api/practice/reading/generate")
    async def reading_generate(body: ReadingRequest) -> dict:
        return await run(tasks.generate_reading, body)

    @app.post("/api/practice/grammar/generate")
    async def grammar_generate(body: GrammarRequest) -> dict:
        return await run(tasks.generate_grammar, body)

    @app.post("/api/practice/reading/annotate")
    async def reading_annotate(body: AnnotateRequest) -> dict:
        return await run(tasks.annotate, body)

    @app.post("/api/practice/reading/word")
    async def reading_word(body: WordRequest) -> dict:
        return await run(tasks.explain_word, body)

    @app.post("/api/practice/chat/correct")
    async def chat_correct(body: CorrectionRequest) -> dict:
        return await run(tasks.correct, body)

    @app.post("/api/practice/realtime")
    async def realtime(body: ChatRequest) -> StreamingResponse:
        """Server-sent events: each ``data:`` is a JSON string chunk of the reply, then ``[DONE]`` (or ``[ERROR]``)."""
        await gate.acquire()
        try:
            chunks = tasks.chat(llm, settings, body).__aiter__()
            # Wait for the first chunk so an upstream failure is a 503, not a 200 that then breaks.
            first = await anext(chunks)
        except StopAsyncIteration:
            gate.release()
            raise EngineError("Claude returned an empty reply") from None
        except BaseException:
            gate.release()
            raise

        async def events() -> AsyncIterator[str]:
            try:
                yield f"data: {json.dumps(first, ensure_ascii=False)}\n\n"
                async for chunk in chunks:
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            except EngineError:
                yield "data: [ERROR]\n\n"
            finally:
                gate.release()

        return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)

    return app

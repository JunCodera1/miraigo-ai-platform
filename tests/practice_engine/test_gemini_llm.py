"""GeminiLlm against a fake Gemini endpoint: checks the request it sends and how it reads replies."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from practice_engine.config import Settings
from practice_engine.errors import EngineError
from practice_engine.llm import GeminiLlm
from practice_engine.schemas import CorrectionDraft

DRAFT = {"corrected": "a", "natural": "b", "explanation": "c", "translation": "d"}


def reply(text: str) -> dict:
    return {
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
    }


class Fake:
    """Serves queued responses and records what it was asked."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.queue: list[tuple[int, bytes, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                outer.requests.append(
                    {
                        "path": self.path,
                        "key": self.headers.get("x-goog-api-key"),
                        "body": json.loads(self.rfile.read(length)),
                    }
                )
                status, payload, kind = outer.queue.pop(0)
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.root = f"http://127.0.0.1:{self.server.server_port}/v1beta"

    def json(self, data: dict, status: int = 200) -> None:
        self.queue.append((status, json.dumps(data).encode(), "application/json"))

    def sse(self, *texts: str) -> None:
        body = "".join(f"data: {json.dumps(reply(text))}\r\n\r\n" for text in texts)
        self.queue.append((200, body.encode(), "text/event-stream"))


@pytest.fixture
def fake():
    server = Fake()
    yield server
    server.server.shutdown()


def llm(fake: Fake) -> GeminiLlm:
    return GeminiLlm(5.0, "test-key", fake.root, delays=(0.01, 0.01))


async def test_parse_sends_the_schema_and_reads_json(fake):
    fake.json(reply(json.dumps(DRAFT)))
    out = await llm(fake).parse(
        model="gemini-test",
        system="be kind",
        messages=[
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "yo"},
            {"role": "user", "content": "x"},
        ],
        output=CorrectionDraft,
        max_tokens=300,
        effort="low",
    )
    assert out.corrected == "a"
    sent = fake.requests[0]
    assert sent["path"] == "/v1beta/models/gemini-test:generateContent"
    assert sent["key"] == "test-key"
    assert sent["body"]["systemInstruction"]["parts"][0]["text"] == "be kind"
    assert [c["role"] for c in sent["body"]["contents"]] == ["user", "model", "user"]
    config = sent["body"]["generationConfig"]
    assert config["maxOutputTokens"] == 300 and config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"]["properties"]["corrected"]


async def test_parse_rejects_invalid_json(fake):
    fake.json(reply("not json"))
    with pytest.raises(EngineError):
        await llm(fake).parse(
            model="m",
            system="s",
            messages=[{"role": "user", "content": "x"}],
            output=CorrectionDraft,
            max_tokens=10,
            effort="low",
        )


async def test_parse_reports_a_blocked_prompt(fake):
    fake.json({"promptFeedback": {"blockReason": "SAFETY"}})
    with pytest.raises(EngineError):
        await llm(fake).parse(
            model="m",
            system="s",
            messages=[{"role": "user", "content": "x"}],
            output=CorrectionDraft,
            max_tokens=10,
            effort="low",
        )


async def test_parse_retries_a_busy_server_then_succeeds(fake):
    fake.json({"error": {"message": "busy"}}, status=503)
    fake.json(reply(json.dumps(DRAFT)))
    out = await llm(fake).parse(
        model="m",
        system="s",
        messages=[{"role": "user", "content": "x"}],
        output=CorrectionDraft,
        max_tokens=10,
        effort="low",
    )
    assert out.corrected == "a" and len(fake.requests) == 2


async def test_parse_turns_an_http_error_into_an_engine_error(fake):
    for _ in range(3):
        fake.json({"error": {"message": "quota"}}, status=429)
    with pytest.raises(EngineError):
        await llm(fake).parse(
            model="m",
            system="s",
            messages=[{"role": "user", "content": "x"}],
            output=CorrectionDraft,
            max_tokens=10,
            effort="low",
        )


async def test_stream_yields_text_chunks(fake):
    fake.sse("こん", "にちは")
    chunks = [
        c
        async for c in llm(fake).stream(
            model="m", system="s", messages=[{"role": "user", "content": "x"}], max_tokens=50, effort="low"
        )
    ]
    assert chunks == ["こん", "にちは"]
    assert fake.requests[0]["path"].endswith("m:streamGenerateContent?alt=sse")


def test_gemini_provider_swaps_the_claude_model_names():
    settings = Settings(provider="gemini")
    assert settings.fast_model.startswith("gemini") and settings.writer_model.startswith("gemini")
    assert Settings().fast_model.startswith("claude")

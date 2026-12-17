"""ClaudeLlm against a fake Anthropic endpoint: checks the request it sends and how it reads replies."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import anthropic
import pytest

from practice_engine.errors import EngineError
from practice_engine.llm import ClaudeLlm
from practice_engine.schemas import CorrectionDraft

DRAFT = {"corrected": "a", "natural": "b", "explanation": "c", "translation": "d"}
USAGE = {"input_tokens": 10, "output_tokens": 5}


def message(text: str, stop="end_turn") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": USAGE,
        "content": [{"type": "text", "text": text}],
    }


def sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


class Fake(BaseHTTPRequestHandler):
    seen: list[dict] = []
    reply: dict = {}
    status = 200

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.seen.append(body)
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            start = {**message(""), "content": []}
            self.wfile.write(sse("message_start", {"type": "message_start", "message": start}))
            self.wfile.write(
                sse(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {"type": "text", "text": ""},
                    },
                )
            )
            for piece in ("こん", "にちは"):
                self.wfile.write(
                    sse(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": {"type": "text_delta", "text": piece},
                        },
                    )
                )
            self.wfile.write(sse("content_block_stop", {"type": "content_block_stop", "index": 0}))
            self.wfile.write(
                sse(
                    "message_delta",
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                        "usage": USAGE,
                    },
                )
            )
            self.wfile.write(sse("message_stop", {"type": "message_stop"}))
            return
        payload = json.dumps(Fake.reply).encode()
        self.send_response(Fake.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def llm(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    Fake.seen = []
    Fake.status = 200
    yield ClaudeLlm(timeout=10)
    server.shutdown()


async def test_parse_sends_a_structured_output_request_with_effort(llm):
    Fake.reply = message(json.dumps(DRAFT))
    result = await llm.parse(
        model="claude-haiku-5-5",
        system="sys",
        messages=[{"role": "user", "content": "hi"}],
        output=CorrectionDraft,
        max_tokens=500,
        effort="low",
    )
    assert result == CorrectionDraft(**DRAFT)
    sent = Fake.seen[0]
    assert (
        sent["model"] == "claude-haiku-5-5"
        and sent["system"] == "sys"
        and sent["output_config"]["effort"] == "low"
    )
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert not {"temperature", "top_p", "top_k", "thinking"} & sent.keys()


async def test_a_refusal_is_an_engine_error(llm):
    Fake.reply = message("", stop="refusal")
    with pytest.raises(EngineError):
        await llm.parse(
            model="claude-haiku-5-5",
            system="s",
            messages=[{"role": "user", "content": "x"}],
            output=CorrectionDraft,
            max_tokens=500,
            effort="low",
        )


async def test_an_upstream_error_is_an_engine_error(llm):
    Fake.status = 400
    Fake.reply = {"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}
    with pytest.raises(EngineError):
        await llm.parse(
            model="claude-haiku-5-5",
            system="s",
            messages=[{"role": "user", "content": "x"}],
            output=CorrectionDraft,
            max_tokens=500,
            effort="low",
        )


async def test_stream_yields_text_pieces(llm):
    pieces = [
        p
        async for p in llm.stream(
            model="claude-haiku-5-5",
            system="s",
            messages=[{"role": "user", "content": "x"}],
            max_tokens=500,
            effort="low",
        )
    ]
    assert (
        pieces == ["こん", "にちは"]
        and Fake.seen[0]["stream"] is True
        and Fake.seen[0]["output_config"] == {"effort": "low"}
    )


def test_sdk_is_importable():
    assert anthropic.AsyncAnthropic

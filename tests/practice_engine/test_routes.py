from __future__ import annotations

import json
from collections.abc import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from practice_engine.app import create_app
from practice_engine.config import Settings
from practice_engine.errors import EngineError
from practice_engine.schemas import (
    AnnotateDraft,
    AnnotationDraft,
    CorrectionDraft,
    GrammarDraft,
    GrammarQuestionDraft,
    ReadingDraft,
    ReadingQuestionDraft,
    ReadingWordDraft,
    WordDraft,
)


class FakeLlm:
    """Plays back queued drafts / chunks and records what it was asked."""

    def __init__(self, *answers, chunks=None, fail=False):
        self.answers = list(answers)
        self.chunks = chunks or []
        self.fail = fail
        self.calls: list[dict] = []

    async def parse(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise EngineError("boom")
        return self.answers.pop(0)

    async def stream(self, **kwargs) -> AsyncIterator[str]:
        self.calls.append(kwargs)
        if self.fail:
            raise EngineError("boom")
        for chunk in self.chunks:
            yield chunk


def client(llm) -> TestClient:
    return TestClient(create_app(llm, Settings()), raise_server_exceptions=False)


def question(correct=1, options=("あ", "い", "う", "え")):
    return ReadingQuestionDraft(
        question="Q?",
        options=list(options),
        correct_index=correct,
        explanation_vi="vì sao",
        explanation_ja="なぜ",
    )


def reading(count=4, **kw):
    return ReadingDraft(
        title="Title",
        passage_lines=["一行目。", "二行目。"],
        questions=[question(**kw) for _ in range(count)],
        vocabulary=[
            ReadingWordDraft(term="学校", reading="がっこう", meaning_vi="trường học") for _ in range(10)
        ],
    )


def test_reading_matches_the_shape_the_app_validates():
    llm = FakeLlm(reading())
    body = (
        client(llm)
        .post(
            "/api/practice/reading/generate",
            json={"proficiencyLevel": "N5", "topic": "school", "length": "short", "questionCount": 4},
        )
        .json()
    )
    assert body["level"] == "N5" and len(body["questions"]) == 4
    assert body["generation"] == {"topic": "school", "length": "short", "questionCount": 4}
    assert body["questions"][0]["correctOptionId"] == "B" and body["questions"][0]["id"] == "q-1"
    assert [o["id"] for o in body["questions"][0]["options"]] == list("ABCD")
    assert len(body["vocabulary"]) == 8 and body["id"].startswith("ai-n5-")
    assert llm.calls[0]["model"] == "claude-sonnet-5-5"


def test_reading_defaults_when_no_settings_are_sent():
    body = (
        client(FakeLlm(reading()))
        .post("/api/practice/reading/generate", json={"proficiencyLevel": "N4"})
        .json()
    )
    assert body["generation"] == {"topic": "daily", "length": "medium", "questionCount": 4}


def test_reading_retries_once_when_the_answer_breaks_a_limit_then_gives_up():
    llm = FakeLlm(reading(count=3), reading(count=4))
    assert (
        client(llm)
        .post("/api/practice/reading/generate", json={"proficiencyLevel": "N5", "questionCount": 4})
        .status_code
        == 200
    )
    assert len(llm.calls) == 2
    llm = FakeLlm(reading(options=("a", "a", "b", "c")), reading(options=("a", "a", "b", "c")))
    assert (
        client(llm).post("/api/practice/reading/generate", json={"proficiencyLevel": "N5"}).status_code == 503
    )


def test_grammar_choice_shuffles_and_keeps_the_answer_index_pointing_at_the_right_choice():
    draft = GrammarDraft(
        questions=[
            GrammarQuestionDraft(
                prompt="わたし ___ 学生です。",
                explanation="vì",
                choices=["は", "が", "を", "に"],
                answer_index=0,
            )
            for _ in range(5)
        ]
    )
    questions = (
        client(FakeLlm(draft))
        .post(
            "/api/practice/grammar/generate",
            json={
                "level": "N5",
                "topic": "A は B",
                "structure": "A は B です",
                "type": "particle",
                "questionCount": 5,
            },
        )
        .json()["questions"]
    )
    assert all(q["type"] == "particle" and q["choices"][q["answerIndex"]] == "は" for q in questions)


def test_grammar_order_keeps_tiles_in_the_correct_order():
    draft = GrammarDraft(
        questions=[
            GrammarQuestionDraft(
                prompt="Tôi là học sinh.", explanation="vì", tiles=["わたし", "は", "学生", "です。"]
            )
            for _ in range(5)
        ]
    )
    questions = (
        client(FakeLlm(draft))
        .post(
            "/api/practice/grammar/generate",
            json={"level": "N5", "topic": "t", "structure": "s", "type": "order", "questionCount": 5},
        )
        .json()["questions"]
    )
    assert questions[0] == {
        "type": "order",
        "prompt": "Tôi là học sinh.",
        "explanation": "vì",
        "tiles": ["わたし", "は", "学生", "です。"],
    }


def test_grammar_wrong_count_is_rejected():
    draft = GrammarDraft(questions=[GrammarQuestionDraft(prompt="p", explanation="e", tiles=["a", "b", "c"])])
    assert (
        client(FakeLlm(draft, draft))
        .post(
            "/api/practice/grammar/generate",
            json={"level": "N5", "topic": "t", "structure": "s", "type": "order", "questionCount": 5},
        )
        .status_code
        == 503
    )


def test_annotate_echoes_the_input_lines():
    llm = FakeLlm(
        AnnotateDraft(
            items=[AnnotationDraft(romaji="a", translation="x"), AnnotationDraft(romaji="b", translation="y")]
        )
    )
    items = client(llm).post("/api/practice/reading/annotate", json={"lines": ["一", "二"]}).json()["items"]
    assert [i["line"] for i in items] == ["一", "二"] and llm.calls[0]["model"] == "claude-haiku-5-5"


def test_word_and_correction():
    c = client(
        FakeLlm(
            WordDraft(
                reading="てんき",
                meaning_vi="thời tiết",
                example_ja="天気がいい。",
                example_vi="Thời tiết đẹp.",
            )
        )
    )
    assert (
        c.post("/api/practice/reading/word", json={"word": "天気", "context": "今日は天気がいい。"}).json()[
            "word"
        ]
        == "天気"
    )
    draft = CorrectionDraft(
        corrected="わたしは学生です。",
        natural="学生です。",
        explanation="ok",
        translation="Tôi là sinh viên.",
    )
    assert (
        client(FakeLlm(draft))
        .post("/api/practice/chat/correct", json={"message": "わたし学生です", "level": "N5"})
        .json()["natural"]
        == "学生です。"
    )


def test_validation_errors_do_not_reach_the_model():
    llm = FakeLlm()
    assert (
        client(llm).post("/api/practice/chat/correct", json={"message": "", "level": "N9"}).status_code == 422
        and not llm.calls
    )


def parse_sse(text: str) -> list[str]:
    return [line[6:] for line in text.split("\n") if line.startswith("data: ")]


def test_chat_streams_json_string_chunks_then_done():
    llm = FakeLlm(chunks=["こんにちは！", "\nXin chào!"])
    response = client(llm).post(
        "/api/practice/realtime",
        json={
            "message": "こんにちは",
            "settings": {
                "proficiencyLevel": "N5",
                "speechRate": 100,
                "scenario": "intro",
                "includeTranslation": True,
            },
            "history": [{"role": "assistant", "content": "初(はじ)めまして。"}],
        },
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    assert [json.loads(e) for e in events[:-1]] == ["こんにちは！", "\nXin chào!"] and events[-1] == "[DONE]"
    sent = llm.calls[0]["messages"]
    assert sent[0] == {"role": "user", "content": "はじめましょう。"} and sent[-1] == {
        "role": "user",
        "content": "こんにちは",
    }
    assert "Vietnamese translation" in llm.calls[0]["system"]


def test_chat_failure_before_any_text_is_a_503_so_the_backend_reports_unavailable():
    assert (
        client(FakeLlm(fail=True))
        .post(
            "/api/practice/realtime", json={"message": "こんにちは", "settings": {"proficiencyLevel": "N5"}}
        )
        .status_code
        == 503
    )
    assert (
        client(FakeLlm(chunks=[]))
        .post(
            "/api/practice/realtime", json={"message": "こんにちは", "settings": {"proficiencyLevel": "N5"}}
        )
        .status_code
        == 503
    )


@pytest.mark.parametrize("path", ["/health"])
def test_health(path):
    assert client(FakeLlm()).get(path).json() == {"status": "ok"}

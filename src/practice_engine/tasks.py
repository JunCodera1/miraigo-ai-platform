"""Each study tool: build the prompt, call Claude, check the result against what the app accepts, shape the response."""

from __future__ import annotations

import random
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TypeVar

from pydantic import BaseModel

from practice_engine import prompts
from practice_engine.config import Settings
from practice_engine.errors import EngineError
from practice_engine.llm import Llm, Messages
from practice_engine.schemas import (
    AnnotateDraft,
    AnnotateRequest,
    ChatRequest,
    CorrectionDraft,
    CorrectionRequest,
    GrammarDraft,
    GrammarRequest,
    ReadingDraft,
    ReadingRequest,
    WordDraft,
    WordRequest,
)

T = TypeVar("T", bound=BaseModel)
OPTION_IDS = "ABCD"
ATTEMPTS = 2


class BadDraft(ValueError):
    """Claude answered, but not within the limits the app enforces."""


async def _attempt(call: Callable[[], Awaitable[T]], check: Callable[[T], dict]) -> dict:
    """Call, validate, and retry once when the answer breaks a limit (an upstream failure is not retried here: the SDK already did)."""
    last: BadDraft | None = None
    for _ in range(ATTEMPTS):
        draft = await call()
        try:
            return check(draft)
        except BadDraft as error:
            last = error
    raise EngineError(f"Claude's answer did not fit the limits: {last}")


def _fit(value: str, limit: int, name: str) -> str:
    value = value.strip()
    if not value:
        raise BadDraft(f"{name} is empty")
    if len(value) > limit:
        raise BadDraft(f"{name} is longer than {limit}")
    return value


def _user(text: str) -> Messages:
    return [{"role": "user", "content": text}]


# --- reading ----------------------------------------------------------------------------------


async def generate_reading(llm: Llm, settings: Settings, request: ReadingRequest) -> dict:
    topic = request.topic or "daily"
    length = request.length or "medium"
    count = request.questionCount or 4
    brief = (
        f"Level: {prompts.LEVEL_NOTE[request.proficiencyLevel]}\nTopic: {prompts.TOPIC_NOTE[topic]}\n"
        f"Length: {prompts.LENGTH_NOTE[length]}\nNumber of questions: exactly {count}."
    )

    def check(draft: ReadingDraft) -> dict:
        lines = [_fit(line, 1000, "passage line") for line in draft.passage_lines]
        if not 1 <= len(lines) <= 30:
            raise BadDraft("passage must have 1-30 lines")
        if len(draft.questions) != count:
            raise BadDraft(f"expected {count} questions, got {len(draft.questions)}")
        questions = []
        for number, item in enumerate(draft.questions, start=1):
            options = [_fit(text, 300, "option") for text in item.options]
            if len(options) != 4 or len(set(options)) != 4:
                raise BadDraft("each question needs four different options")
            if not 0 <= item.correct_index < 4:
                raise BadDraft("correct_index out of range")
            questions.append(
                {
                    "id": f"q-{number}",
                    "question": _fit(item.question, 400, "question"),
                    "options": [{"id": OPTION_IDS[i], "text": text} for i, text in enumerate(options)],
                    "correctOptionId": OPTION_IDS[item.correct_index],
                    "explanationVi": _fit(item.explanation_vi, 1200, "explanation_vi"),
                    "explanationJa": _fit(item.explanation_ja, 1200, "explanation_ja"),
                }
            )
        vocabulary = [
            {
                "term": _fit(word.term, 35, "term"),
                "reading": _fit(word.reading, 60, "reading"),
                "meaningVi": _fit(word.meaning_vi, 200, "meaning"),
            }
            for word in draft.vocabulary[:8]
        ]
        return {
            "id": f"ai-{request.proficiencyLevel.lower()}-{uuid.uuid4().hex[:10]}",
            "level": request.proficiencyLevel,
            "title": _fit(draft.title, 150, "title"),
            "passageLines": lines,
            "questions": questions,
            "vocabulary": vocabulary,
            "generation": {"topic": topic, "length": length, "questionCount": count},
        }

    return await _attempt(
        lambda: llm.parse(
            model=settings.writer_model,
            system=prompts.READING,
            messages=_user(brief),
            output=ReadingDraft,
            max_tokens=6000,
            effort="low",
        ),
        check,
    )


# --- grammar ----------------------------------------------------------------------------------


async def generate_grammar(llm: Llm, settings: Settings, request: GrammarRequest) -> dict:
    brief = (
        f"Level: {prompts.LEVEL_NOTE[request.level]}\nGrammar point: {request.topic}\nStructure: {request.structure}\n"
        f"Number of questions: exactly {request.questionCount}.\n{prompts.GRAMMAR_TYPE[request.type]}"
    )

    def check(draft: GrammarDraft) -> dict:
        if len(draft.questions) != request.questionCount:
            raise BadDraft(f"expected {request.questionCount} questions, got {len(draft.questions)}")
        questions = []
        for item in draft.questions:
            base = {
                "type": request.type,
                "prompt": _fit(item.prompt, 300, "prompt"),
                "explanation": _fit(item.explanation, 700, "explanation"),
            }
            if request.type == "order":
                tiles = [_fit(tile, 300, "tile") for tile in item.tiles or []]
                if not 3 <= len(tiles) <= 10 or len(set(tiles)) < 2:
                    raise BadDraft("order needs 3-10 tiles that are not all the same")
                questions.append({**base, "tiles": tiles})
                continue
            choices = [_fit(choice, 300, "choice") for choice in item.choices or []]
            if len(choices) != 4 or len(set(choices)) != 4:
                raise BadDraft("choice needs four distinct choices")
            if item.answer_index is None or not 0 <= item.answer_index < 4:
                raise BadDraft("answer_index out of range")
            # Models favour certain positions for the right answer, so shuffle and track it.
            order = list(range(4))
            random.shuffle(order)
            questions.append(
                {
                    **base,
                    "choices": [choices[i] for i in order],
                    "answerIndex": order.index(item.answer_index),
                }
            )
        return {"questions": questions}

    return await _attempt(
        lambda: llm.parse(
            model=settings.writer_model,
            system=prompts.GRAMMAR,
            messages=_user(brief),
            output=GrammarDraft,
            max_tokens=8000,
            effort="low",
        ),
        check,
    )


# --- annotation, words, corrections -----------------------------------------------------------


async def annotate(llm: Llm, settings: Settings, request: AnnotateRequest) -> dict:
    numbered = "\n".join(f"{n}. {line}" for n, line in enumerate(request.lines, start=1))

    def check(draft: AnnotateDraft) -> dict:
        if len(draft.items) != len(request.lines):
            raise BadDraft(f"expected {len(request.lines)} items, got {len(draft.items)}")
        return {
            "items": [
                {"line": line, "romaji": item.romaji.strip(), "translation": item.translation.strip()}
                for line, item in zip(request.lines, draft.items, strict=True)
            ]
        }

    return await _attempt(
        lambda: llm.parse(
            model=settings.fast_model,
            system=prompts.ANNOTATE,
            messages=_user(numbered),
            output=AnnotateDraft,
            max_tokens=4000,
            effort="low",
        ),
        check,
    )


async def explain_word(llm: Llm, settings: Settings, request: WordRequest) -> dict:
    def check(draft: WordDraft) -> dict:
        return {
            "word": request.word,
            "reading": _fit(draft.reading, 80, "reading"),
            "meaningVi": _fit(draft.meaning_vi, 400, "meaning"),
            "exampleJa": _fit(draft.example_ja, 400, "example"),
            "exampleVi": _fit(draft.example_vi, 400, "example translation"),
        }

    return await _attempt(
        lambda: llm.parse(
            model=settings.fast_model,
            system=prompts.WORD,
            messages=_user(f"Word: {request.word}\nSentence: {request.context}"),
            output=WordDraft,
            max_tokens=1200,
            effort="low",
        ),
        check,
    )


async def correct(llm: Llm, settings: Settings, request: CorrectionRequest) -> dict:
    def check(draft: CorrectionDraft) -> dict:
        return {
            "corrected": _fit(draft.corrected, 450, "corrected"),
            "natural": _fit(draft.natural, 450, "natural"),
            "explanation": _fit(draft.explanation, 650, "explanation"),
            "translation": _fit(draft.translation, 450, "translation"),
        }

    return await _attempt(
        lambda: llm.parse(
            model=settings.fast_model,
            system=prompts.CORRECTION,
            messages=_user(
                f"Level: {prompts.LEVEL_NOTE[request.level]}\nLearner's sentence: {request.message}"
            ),
            output=CorrectionDraft,
            max_tokens=1500,
            effort="low",
        ),
        check,
    )


# --- chat -------------------------------------------------------------------------------------


def chat_messages(request: ChatRequest) -> Messages:
    turns: Messages = [{"role": turn.role, "content": turn.content} for turn in request.history]
    if turns and turns[0]["role"] == "assistant":
        # The conversation must open with the learner; the app's history starts with the partner's opening line.
        turns.insert(0, {"role": "user", "content": "はじめましょう。"})
    turns.append({"role": "user", "content": request.message})
    return turns


def chat(llm: Llm, settings: Settings, request: ChatRequest) -> AsyncIterator[str]:
    s = request.settings
    return llm.stream(
        model=settings.fast_model,
        system=prompts.chat_system(s.proficiencyLevel, s.scenario, bool(s.includeTranslation), s.speechRate),
        messages=chat_messages(request),
        max_tokens=800,
        effort="low",
    )

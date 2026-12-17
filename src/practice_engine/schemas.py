"""Request bodies (what the MiraiGo backend forwards) and the drafts Claude fills in.

Drafts are deliberately free of length constraints: the structured-output schema stays simple and
``tasks`` validates against the limits the app enforces, retrying once when a draft breaks them.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Level = Literal["N1", "N2", "N3", "N4", "N5"]


class ReadingRequest(BaseModel):
    proficiencyLevel: Level
    topic: Literal["daily", "family", "school", "travel"] | None = None
    length: Literal["short", "medium", "long"] | None = None
    questionCount: int | None = Field(default=None, ge=3, le=6)


class GrammarRequest(BaseModel):
    level: Level
    topic: str = Field(max_length=120)
    structure: str = Field(max_length=250)
    type: Literal["choice", "order", "particle"]
    questionCount: int = Field(ge=5, le=20)


class AnnotateRequest(BaseModel):
    lines: list[str] = Field(min_length=1, max_length=30)


class WordRequest(BaseModel):
    word: str = Field(min_length=1, max_length=30)
    context: str = Field(min_length=1, max_length=400)


class CorrectionRequest(BaseModel):
    message: str = Field(min_length=1, max_length=450)
    level: Level


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=3000)


class ChatSettings(BaseModel):
    proficiencyLevel: Level
    speechRate: int = Field(default=100, ge=70, le=130)
    scenario: Literal["intro", "shop", "direction", "restaurant"] | None = None
    includeTranslation: bool | None = None


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1500)
    settings: ChatSettings
    history: list[ChatTurn] = Field(default_factory=list, max_length=12)


# --- drafts Claude produces -------------------------------------------------------------------


class ReadingQuestionDraft(BaseModel):
    question: str
    options: list[str]
    correct_index: int
    explanation_vi: str
    explanation_ja: str


class ReadingWordDraft(BaseModel):
    term: str
    reading: str
    meaning_vi: str


class ReadingDraft(BaseModel):
    title: str
    passage_lines: list[str]
    questions: list[ReadingQuestionDraft]
    vocabulary: list[ReadingWordDraft]


class GrammarQuestionDraft(BaseModel):
    prompt: str
    explanation: str
    # choice / particle: four distinct choices and the index of the right one.
    choices: list[str] | None = None
    answer_index: int | None = None
    # order: the tiles of the finished sentence, in the correct order.
    tiles: list[str] | None = None


class GrammarDraft(BaseModel):
    questions: list[GrammarQuestionDraft]


class AnnotationDraft(BaseModel):
    romaji: str
    translation: str


class AnnotateDraft(BaseModel):
    items: list[AnnotationDraft]


class WordDraft(BaseModel):
    reading: str
    meaning_vi: str
    example_ja: str
    example_vi: str


class CorrectionDraft(BaseModel):
    corrected: str
    natural: str
    explanation: str
    translation: str

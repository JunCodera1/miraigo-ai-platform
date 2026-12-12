"""Cut text into sentences short enough for a speech model to read in one go."""

from __future__ import annotations

import re

_AFTER_STOP = re.compile(r"(?<=[。！？!?])")
_AFTER_COMMA = re.compile(r"(?<=[、，,])")


def split_sentences(text: str, max_chars: int = 60) -> list[str]:
    """Sentences split at 。！？ and line breaks; any longer than ``max_chars`` are cut again at commas.

    Cloned-voice models stay reliable on a few seconds of speech, so a long paragraph is read sentence by sentence.
    """
    pieces: list[str] = []
    for line in text.replace("\r", "").split("\n"):
        for sentence in _AFTER_STOP.split(line):
            sentence = sentence.strip()
            if sentence:
                pieces.extend(_cut(sentence, max_chars))
    return pieces


def _cut(sentence: str, max_chars: int) -> list[str]:
    if len(sentence) <= max_chars:
        return [sentence]
    parts: list[str] = []
    current = ""
    for clause in _AFTER_COMMA.split(sentence):
        if current and len(current) + len(clause) > max_chars:
            parts.append(current)
            current = ""
        current += clause
        while len(current) > max_chars:  # no comma to cut at
            parts.append(current[:max_chars])
            current = current[max_chars:]
    if current:
        parts.append(current)
    return parts

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Query, Request

from japanese_ai.core import errors
from japanese_ai.core.envelope import ApiResponse, success
from japanese_ai.core.errors import AppError
from japanese_ai.gateway.deps import ContainerDep, PrincipalDep
from japanese_ai.gateway.schemas import DictionaryEntryOut, DictionaryOut, SenseOut, VietnameseOut
from japanese_ai.services.dictionary.store import ATTRIBUTION
from japanese_ai.services.language import kana

router = APIRouter(prefix="/api/v1/dictionary", tags=["dictionary"])


@router.get("/lookup", summary="Meanings of a word given in its dictionary form")
async def lookup(
    request: Request,
    container: ContainerDep,
    _: PrincipalDep,
    term: str = Query(min_length=1, max_length=40),
) -> ApiResponse[DictionaryOut]:
    term = term.strip()
    if not term:
        raise AppError(errors.VALIDATION_FAILED, "Term is empty.", 422)
    dictionary = container.dictionary
    if not dictionary.available:
        raise AppError(errors.FEATURE_DISABLED, "The dictionary has not been installed.", 503)

    def search():
        tokens = container.analyzer.tokenize(term, "C")
        reading = "".join(token.reading or token.surface for token in tokens)
        # いる is normally 居る: the analyser's normalised spelling picks the right homophone.
        written = tokens[0].normalized if len(tokens) == 1 else None
        return reading, dictionary.entries(term, reading, written), dictionary.vietnamese(term, reading)

    reading, entries, vietnamese = await asyncio.to_thread(search)
    return success(
        request,
        DictionaryOut(
            term=term,
            reading=kana.to_hiragana(reading),
            entries=[
                DictionaryEntryOut(
                    kanji=entry.kanji,
                    kana=entry.kana,
                    common=entry.common,
                    senses=[SenseOut(pos=sense.pos, gloss=sense.gloss) for sense in entry.senses],
                )
                for entry in entries
            ],
            vietnamese=[VietnameseOut(pos=pos, gloss=gloss) for pos, gloss in vietnamese],
            attribution=ATTRIBUTION,
        ),
    )

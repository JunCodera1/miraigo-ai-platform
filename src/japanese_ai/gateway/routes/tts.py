"""Text to speech: read Japanese text aloud in a preset voice or in a learner's own cloned voice."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from japanese_ai.core import errors
from japanese_ai.core.envelope import ApiResponse, CamelModel, success
from japanese_ai.core.errors import AppError
from japanese_ai.gateway.deps import ContainerDep, InferencePrincipalDep, PrincipalDep
from japanese_ai.providers.base import AudioClip, TranscribeOptions

router = APIRouter(prefix="/api/v1/tts", tags=["tts"])
_VOICE_ID = re.compile(r"^[a-z]+-[A-Za-z0-9]{1,16}$")


class VoiceOut(CamelModel):
    id: str
    name: str
    kind: str
    favorite: bool
    credit: str | None = None
    created_at: str | None = None


class VoicesOut(CamelModel):
    voices: list[VoiceOut]
    clone_available: bool
    max_chars: int
    max_voices: int


class SynthesizeIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    voice_id: str = Field(alias="voiceId", pattern=_VOICE_ID.pattern)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)


class SynthesisOut(CamelModel):
    audio_id: str
    duration_seconds: float
    characters: int
    sentences: int
    cached: bool
    audio_path: str


class FavoriteIn(BaseModel):
    favorite: bool


def _voice(view) -> VoiceOut:
    return VoiceOut(
        id=view.id,
        name=view.name,
        kind=view.kind,
        favorite=view.favorite,
        credit=view.credit,
        created_at=view.created_at,
    )


def _check_voice_id(voice_id: str) -> None:
    if not _VOICE_ID.match(voice_id):
        raise AppError(errors.NOT_FOUND, "Voice not found.", 404)


@router.get("/voices", summary="Voices the learner can use: their own, then the presets (favourites first)")
async def voices(
    request: Request, container: ContainerDep, principal: PrincipalDep
) -> ApiResponse[VoicesOut]:
    tts = container.tts
    return success(
        request,
        VoicesOut(
            voices=[_voice(v) for v in tts.list_voices(principal.label)],
            clone_available=tts.clones.available,
            max_chars=container.settings.tts_max_chars,
            max_voices=container.settings.tts_max_voices_per_user,
        ),
    )


@router.post("/voices", status_code=201, summary="Save the learner's own voice from a 3-10 second recording")
async def create_voice(
    request: Request,
    container: ContainerDep,
    principal: InferencePrincipalDep,
    file: Annotated[
        UploadFile, File(description="A clear recording of the learner reading something in Japanese")
    ],
    name: Annotated[str, Form(min_length=1, max_length=40)],
    consent: Annotated[
        bool, Form(description="The voice is the learner's own, or they have its owner's permission")
    ],
    reference_text: Annotated[
        str | None,
        Form(
            alias="referenceText",
            max_length=200,
            description="What is said in the recording; recognised automatically when omitted",
        ),
    ] = None,
) -> ApiResponse[VoiceOut]:
    if not consent:
        raise AppError(
            errors.VALIDATION_FAILED,
            "Confirm that this is your own voice, or that you have permission to use it.",
            422,
        )
    name = name.strip()
    if not name:
        raise AppError(errors.VALIDATION_FAILED, "Name is empty.", 422)

    async def transcribe(clip: AudioClip) -> str:
        routed = await container.router.transcribe(clip, TranscribeOptions(language="ja"))
        return routed.value.text

    view = await container.tts.create_clone(
        principal.label, name=name, upload=file.file, reference_text=reference_text, transcribe=transcribe
    )
    return success(request, _voice(view), status=201)


@router.patch("/voices/{voice_id}", summary="Mark a voice as a favourite, or not")
async def favorite(
    voice_id: str, body: FavoriteIn, request: Request, container: ContainerDep, principal: PrincipalDep
) -> ApiResponse[dict]:
    _check_voice_id(voice_id)
    container.tts.set_favorite(principal.label, voice_id, body.favorite)
    return success(request, {"id": voice_id, "favorite": body.favorite})


@router.delete("/voices/{voice_id}", summary="Delete one of the learner's own voices")
async def delete_voice(
    voice_id: str, request: Request, container: ContainerDep, principal: PrincipalDep
) -> ApiResponse[dict]:
    _check_voice_id(voice_id)
    container.tts.delete_voice(principal.label, voice_id)
    return success(request, {"id": voice_id, "deleted": True})


@router.post("/synthesize", summary="Read text aloud; returns where to fetch the audio")
async def synthesize(
    request: Request, body: SynthesizeIn, container: ContainerDep, principal: InferencePrincipalDep
) -> ApiResponse[SynthesisOut]:
    result = await container.tts.synthesize(
        principal.label, text=body.text, voice_id=body.voice_id, speed=body.speed
    )
    return success(
        request,
        SynthesisOut(
            audio_id=result.audio_id,
            duration_seconds=result.duration_seconds,
            characters=result.characters,
            sentences=result.sentences,
            cached=result.cached,
            audio_path=f"/api/v1/tts/audio/{result.audio_id}",
        ),
    )


@router.get(
    "/audio/{audio_id}",
    summary="The generated audio (MP3); only its owner can fetch it",
    response_class=FileResponse,
)
async def audio(audio_id: str, container: ContainerDep, principal: PrincipalDep) -> FileResponse:
    info = container.tts.audio(principal.label, audio_id)
    return FileResponse(
        info.path, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=3600"}
    )

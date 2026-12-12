"""Text to speech for learners: preset voices, a learner's own cloned voices, favourites, cached audio."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import numpy as np

from japanese_ai.core import errors
from japanese_ai.core.config import Settings
from japanese_ai.core.errors import AppError
from japanese_ai.core.logging import get_logger
from japanese_ai.providers.base import AudioClip
from japanese_ai.services.speech import audio as media
from japanese_ai.services.tts.engines import (
    SAMPLE_RATE,
    CloneEngine,
    OmniVoiceEngine,
    PresetEngine,
    VoicevoxEngine,
)
from japanese_ai.services.tts.store import AudioInfo, CloneVoice, TtsStore
from japanese_ai.services.tts.text import split_sentences

log = get_logger("tts")
MIN_SPEED, MAX_SPEED = 0.7, 1.3
REFERENCE_MAX_SECONDS = 10.0  # OmniVoice: longer references slow it down and can degrade the clone
REFERENCE_MIN_SECONDS = 3.0
UPLOAD_MAX_SECONDS = 60.0
SILENCE_SECONDS = 0.3


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    style: int
    credit: str


# Characters the app already credits (see the app's VOICE_CREDIT) plus a few more, one voice style each.
PRESETS = (
    Preset("vv-2", "四国めたん", 2, "VOICEVOX:四国めたん"),
    Preset("vv-8", "春日部つむぎ", 8, "VOICEVOX:春日部つむぎ"),
    Preset("vv-10", "雨晴はう", 10, "VOICEVOX:雨晴はう"),
    Preset("vv-14", "冥鳴ひまり", 14, "VOICEVOX:冥鳴ひまり"),
    Preset("vv-11", "玄野武宏", 11, "VOICEVOX:玄野武宏"),
    Preset("vv-13", "青山龍星", 13, "VOICEVOX:青山龍星"),
)


@dataclass(frozen=True)
class VoiceView:
    id: str
    name: str
    kind: str  # "preset" | "clone"
    favorite: bool
    credit: str | None = None
    created_at: str | None = None


@dataclass(frozen=True)
class Synthesis:
    audio_id: str
    duration_seconds: float
    characters: int
    sentences: int
    cached: bool


class TtsService:
    def __init__(
        self, settings: Settings, *, presets: PresetEngine | None = None, clones: CloneEngine | None = None
    ):
        self.settings = settings
        self.store = TtsStore(settings.tts_dir)
        self.presets = presets or VoicevoxEngine(
            settings.accent_engine_url, timeout_seconds=settings.accent_timeout_seconds * 3
        )
        self.clones = clones or OmniVoiceEngine(settings.tts_omnivoice_model, settings.tts_device)
        # One cloned-voice job at a time (one small GPU); waiting for it must not block ASR, so it has its own lock.
        self._clone_slot = asyncio.Semaphore(1)

    @property
    def presets_available(self) -> bool:
        return bool(getattr(self.presets, "available", True))

    # --- voices ---------------------------------------------------------------------------
    def list_voices(self, owner: str) -> list[VoiceView]:
        favorites = self.store.favorites(owner)
        voices = [
            VoiceView(v.id, v.name, "clone", v.id in favorites, created_at=v.created_at)
            for v in self.store.list_clones(owner)
        ]
        if self.presets_available:
            voices += [VoiceView(p.id, p.name, "preset", p.id in favorites, credit=p.credit) for p in PRESETS]
        # Favourites first, the learner's own voices before the presets, otherwise in a stable order.
        return sorted(voices, key=lambda v: (not v.favorite, v.kind != "clone"))

    def set_favorite(self, owner: str, voice_id: str, favorite: bool) -> None:
        self._voice_exists(owner, voice_id)
        self.store.set_favorite(owner, voice_id, favorite)

    def delete_voice(self, owner: str, voice_id: str) -> None:
        if not self.store.delete_clone(owner, voice_id):
            raise AppError(errors.NOT_FOUND, "Voice not found.", 404)

    def _voice_exists(self, owner: str, voice_id: str) -> None:
        if any(p.id == voice_id for p in PRESETS) or self.store.get_clone(owner, voice_id):
            return
        raise AppError(errors.NOT_FOUND, "Voice not found.", 404)

    async def create_clone(
        self,
        owner: str,
        *,
        name: str,
        upload: BinaryIO,
        reference_text: str | None,
        transcribe: Callable[[AudioClip], Awaitable[str]],
    ) -> VoiceView:
        if not self.clones.available:
            raise AppError(errors.FEATURE_DISABLED, "Cloned voices are not installed on this server.", 503)
        if len(self.store.list_clones(owner)) >= self.settings.tts_max_voices_per_user:
            raise AppError(
                errors.VALIDATION_FAILED,
                f"You can keep at most {self.settings.tts_max_voices_per_user} voices.",
                422,
            )
        s = self.settings
        staged = await media.stage_upload(upload, s.max_upload_bytes, s.temp_dir)
        descriptor, name_ = tempfile.mkstemp(prefix="jai-ref-", suffix=".wav", dir=s.temp_dir)
        os.close(descriptor)
        trimmed = Path(name_)
        voice: CloneVoice | None = None
        try:
            await media.probe(staged, s.ffprobe_path)
            # Mono 24 kHz, the model's own rate; only the first 10 seconds are used.
            await _ffmpeg(s.ffmpeg_path, "-i", str(staged), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
                          "-t", str(REFERENCE_MAX_SECONDS), "-y", str(trimmed))  # fmt: skip
            clip = await media.decode(trimmed, REFERENCE_MAX_SECONDS + 1, s.ffmpeg_path)
            if clip.duration < REFERENCE_MIN_SECONDS:
                raise AppError(errors.AUDIO_EMPTY, "The sample is too short: record at least 3 seconds.", 400)
            if clip.rms < 0.005:
                raise AppError(errors.AUDIO_EMPTY, "The sample is almost silent.", 400)
            text = (reference_text or "").strip() or (await transcribe(clip)).strip()
            if not text:
                raise AppError(errors.AUDIO_EMPTY, "No speech was recognised in the sample.", 400)
            voice = self.store.new_clone(
                owner, name, text, datetime.now(tz=UTC).isoformat(timespec="seconds")
            )
            shutil.move(str(trimmed), voice.reference_audio)  # the temp dir may be on another disk
            await self._with_clone_slot(
                lambda: asyncio.to_thread(
                    self.clones.create_prompt, voice.reference_audio, text, voice.prompt
                )
            )
            self.store.commit(voice)
        except BaseException:
            if voice is not None:
                self.store.discard(voice)
            raise
        finally:
            media.discard(staged)
            media.discard(trimmed)
        return VoiceView(voice.id, voice.name, "clone", False, created_at=voice.created_at)

    # --- synthesis ------------------------------------------------------------------------
    async def synthesize(self, owner: str, *, text: str, voice_id: str, speed: float) -> Synthesis:
        text = text.strip()
        if not text:
            raise AppError(errors.VALIDATION_FAILED, "Text is empty.", 422)
        if len(text) > self.settings.tts_max_chars:
            raise AppError(
                errors.VALIDATION_FAILED,
                f"Text is longer than {self.settings.tts_max_chars} characters.",
                422,
            )
        speed = min(MAX_SPEED, max(MIN_SPEED, speed))
        preset = next((p for p in PRESETS if p.id == voice_id), None)
        clone = None if preset else self.store.get_clone(owner, voice_id)
        if preset is None and clone is None:
            raise AppError(errors.NOT_FOUND, "Voice not found.", 404)
        if clone is not None and not self.clones.available:
            raise AppError(errors.FEATURE_DISABLED, "Cloned voices are not installed on this server.", 503)

        audio_id = TtsStore.audio_id(owner, voice_id, speed, text)
        sentences = split_sentences(text)
        if (hit := self.store.audio(owner, audio_id)) is not None:
            return Synthesis(audio_id, hit.duration_seconds, hit.characters, len(sentences), cached=True)

        pieces: list[np.ndarray] = []
        gap = np.zeros(int(SAMPLE_RATE * SILENCE_SECONDS), dtype=np.float32)
        for sentence in sentences:
            if preset is not None:
                samples = await self.presets.synthesize(preset.style, sentence, speed)
            else:
                prompt = clone.prompt  # type: ignore[union-attr]
                samples = await self._with_clone_slot(
                    lambda sentence=sentence, prompt=prompt: asyncio.to_thread(
                        self.clones.synthesize, prompt, sentence, speed
                    )
                )
            pieces += [samples, gap]
        audio = np.concatenate(pieces[:-1]) if pieces else np.zeros(0, dtype=np.float32)
        duration = round(len(audio) / SAMPLE_RATE, 2)
        mp3 = await _to_mp3(self.settings.ffmpeg_path, audio)
        self.store.save_audio(owner, audio_id, voice_id, mp3, duration, len(text))
        self.store.purge_audio(self.settings.tts_audio_ttl_hours * 3600)
        return Synthesis(audio_id, duration, len(text), len(sentences), cached=False)

    def audio(self, owner: str, audio_id: str) -> AudioInfo:
        info = self.store.audio(owner, audio_id)
        if info is None:
            raise AppError(errors.NOT_FOUND, "Audio not found or expired.", 404)
        return info

    async def _with_clone_slot(self, work):
        try:
            await asyncio.wait_for(
                self._clone_slot.acquire(), timeout=self.settings.tts_queue_timeout_seconds
            )
        except TimeoutError:
            raise AppError(errors.BUSY, "The voice model is busy. Try again in a moment.", 503) from None
        try:
            return await work()
        except AppError:
            raise
        except Exception:
            log.exception("cloned voice failed")
            raise AppError(
                errors.PROVIDER_UNAVAILABLE, "The cloned voice could not be generated.", 503
            ) from None
        finally:
            self._clone_slot.release()


async def _ffmpeg(ffmpeg: str, *args: str) -> None:
    code, _, _ = await media._run(
        ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file", *args, timeout=60.0
    )  # noqa: SLF001
    if code != 0:
        raise AppError(errors.AUDIO_INVALID, "The audio could not be converted.", 400)


async def _to_mp3(ffmpeg: str, samples: np.ndarray) -> bytes:
    process = await asyncio.create_subprocess_exec(
        ffmpeg, "-nostdin", "-v", "error", "-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
        "-codec:a", "libmp3lame", "-b:a", "96k", "-f", "mp3", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    stdout, _ = await process.communicate(np.clip(samples, -1.0, 1.0).astype("<f4").tobytes())
    if process.returncode != 0 or not stdout:
        raise AppError(errors.INTERNAL_ERROR, "The audio could not be encoded.", 500)
    return stdout


__all__ = ["PRESETS", "Synthesis", "TtsService", "VoiceView"]

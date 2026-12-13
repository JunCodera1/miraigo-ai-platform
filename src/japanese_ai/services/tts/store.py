"""What the TTS feature keeps on disk, per user: cloned voices, favourites, and generated audio."""

from __future__ import annotations

import contextlib
import hashlib
import json
import secrets
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


def _owner_key(owner: str) -> str:
    return hashlib.sha256(owner.encode()).hexdigest()[:20]


@dataclass(frozen=True)
class CloneVoice:
    id: str
    name: str
    reference_text: str
    created_at: str
    consented_at: str
    directory: Path

    @property
    def reference_audio(self) -> Path:
        return self.directory / "ref.wav"

    @property
    def prompt(self) -> Path:
        return self.directory / "prompt.pt"


@dataclass(frozen=True)
class AudioInfo:
    id: str
    owner: str
    voice_id: str
    duration_seconds: float
    characters: int
    path: Path


class TtsStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    # --- cloned voices --------------------------------------------------------------------
    def _voices_dir(self, owner: str) -> Path:
        return self.root / "voices" / _owner_key(owner)

    def list_clones(self, owner: str) -> list[CloneVoice]:
        base = self._voices_dir(owner)
        voices = []
        for meta in sorted(base.glob("*/meta.json")) if base.exists() else []:
            with contextlib.suppress(OSError, ValueError, KeyError):
                voices.append(self._read(meta))
        return sorted(voices, key=lambda voice: voice.created_at)

    def get_clone(self, owner: str, voice_id: str) -> CloneVoice | None:
        if not voice_id.startswith("clone-") or not voice_id[6:].isalnum():
            return None
        meta = self._voices_dir(owner) / voice_id / "meta.json"
        try:
            return self._read(meta)
        except (OSError, ValueError, KeyError):
            return None

    def new_clone(self, owner: str, name: str, reference_text: str, consented_at: str) -> CloneVoice:
        """Reserve a voice directory; the caller fills in ``ref.wav`` and ``prompt.pt``, then calls ``commit``."""
        voice_id = f"clone-{secrets.token_hex(6)}"
        directory = self._voices_dir(owner) / voice_id
        directory.mkdir(parents=True)
        return CloneVoice(
            id=voice_id,
            name=name,
            reference_text=reference_text,
            created_at=datetime.now(tz=UTC).isoformat(timespec="seconds"),
            consented_at=consented_at,
            directory=directory,
        )

    def commit(self, voice: CloneVoice) -> None:
        meta = {
            "name": voice.name,
            "referenceText": voice.reference_text,
            "createdAt": voice.created_at,
            "consentedAt": voice.consented_at,
        }
        (voice.directory / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    def delete_clone(self, owner: str, voice_id: str) -> bool:
        voice = self.get_clone(owner, voice_id)
        if voice is None:
            return False
        shutil.rmtree(voice.directory, ignore_errors=True)
        self.set_favorite(owner, voice_id, False)
        return True

    def discard(self, voice: CloneVoice) -> None:
        shutil.rmtree(voice.directory, ignore_errors=True)

    @staticmethod
    def _read(meta: Path) -> CloneVoice:
        data = json.loads(meta.read_text(encoding="utf-8"))
        return CloneVoice(
            id=meta.parent.name,
            name=str(data["name"]),
            reference_text=str(data["referenceText"]),
            created_at=str(data["createdAt"]),
            consented_at=str(data["consentedAt"]),
            directory=meta.parent,
        )

    # --- favourites -----------------------------------------------------------------------
    def _favorites_file(self, owner: str) -> Path:
        return self.root / "favorites" / f"{_owner_key(owner)}.json"

    def favorites(self, owner: str) -> set[str]:
        try:
            return set(json.loads(self._favorites_file(owner).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return set()

    def set_favorite(self, owner: str, voice_id: str, favorite: bool) -> None:
        current = self.favorites(owner)
        updated = current | {voice_id} if favorite else current - {voice_id}
        if updated == current:
            return
        path = self._favorites_file(owner)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sorted(updated)), encoding="utf-8")

    # --- generated audio ------------------------------------------------------------------
    def _audio_dir(self) -> Path:
        return self.root / "audio"

    @staticmethod
    def audio_id(owner: str, voice_id: str, speed: float, text: str) -> str:
        key = json.dumps([owner, voice_id, round(speed, 2), text], ensure_ascii=False)
        return hashlib.sha256(key.encode()).hexdigest()[:32]

    def audio(self, owner: str, audio_id: str) -> AudioInfo | None:
        if not audio_id.isalnum():
            return None
        meta = self._audio_dir() / f"{audio_id}.json"
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        path = self._audio_dir() / f"{audio_id}.mp3"
        if data.get("owner") != owner or not path.exists():
            return None
        return AudioInfo(audio_id, owner, data["voiceId"], data["durationSeconds"], data["characters"], path)

    def save_audio(
        self, owner: str, audio_id: str, voice_id: str, mp3: bytes, duration: float, characters: int
    ) -> AudioInfo:
        directory = self._audio_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{audio_id}.mp3"
        partial = path.with_suffix(".part")
        partial.write_bytes(mp3)
        partial.replace(path)
        meta = {"owner": owner, "voiceId": voice_id, "durationSeconds": duration, "characters": characters}
        (directory / f"{audio_id}.json").write_text(json.dumps(meta), encoding="utf-8")
        return AudioInfo(audio_id, owner, voice_id, duration, characters, path)

    def purge_audio(self, max_age_seconds: float) -> None:
        cutoff = time.time() - max_age_seconds
        for file in self._audio_dir().glob("*") if self._audio_dir().exists() else []:
            with contextlib.suppress(OSError):
                if file.stat().st_mtime < cutoff:
                    file.unlink()

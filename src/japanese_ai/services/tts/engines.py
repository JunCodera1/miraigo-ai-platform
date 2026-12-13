"""The two voices behind the feature: VOICEVOX for the preset voices, OmniVoice for a learner's own cloned voice."""

from __future__ import annotations

import importlib.util
import io
import threading
import wave
from pathlib import Path
from typing import Protocol

import httpx
import numpy as np

from japanese_ai.core import errors
from japanese_ai.core.errors import AppError

SAMPLE_RATE = 24000


class PresetEngine(Protocol):
    async def synthesize(self, style: int, text: str, speed: float) -> np.ndarray: ...


class CloneEngine(Protocol):
    @property
    def available(self) -> bool: ...

    def create_prompt(self, reference_audio: Path, reference_text: str, output: Path) -> None: ...

    def synthesize(self, prompt: Path, text: str, speed: float) -> np.ndarray: ...


class VoicevoxEngine:
    """Fast, runs without a GPU. ``base_url`` empty disables the preset voices."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._client = (
            httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_seconds, transport=transport)
            if base_url
            else None
        )

    @property
    def available(self) -> bool:
        return self._client is not None

    async def synthesize(self, style: int, text: str, speed: float) -> np.ndarray:
        if self._client is None:
            raise AppError(errors.FEATURE_DISABLED, "Preset voices are not configured.", 503)
        try:
            query = await self._client.post("/audio_query", params={"text": text, "speaker": style})
            query.raise_for_status()
            body = query.json()
            body["speedScale"] = speed
            audio = await self._client.post("/synthesis", params={"speaker": style}, json=body)
            audio.raise_for_status()
        except (httpx.HTTPError, ValueError):
            raise AppError(errors.PROVIDER_UNAVAILABLE, "The voice engine is not available.", 503) from None
        return _read_wav(audio.content)


def _read_wav(data: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(data)) as wav:
        if wav.getsampwidth() != 2 or wav.getnchannels() != 1:
            raise AppError(
                errors.PROVIDER_UNAVAILABLE, "The voice engine returned an unexpected format.", 503
            )
        rate = wav.getframerate()
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if rate != SAMPLE_RATE:
        samples = np.interp(
            np.linspace(0, len(samples), int(len(samples) * SAMPLE_RATE / rate), endpoint=False),
            np.arange(len(samples)),
            samples,
        ).astype(np.float32)
    return samples


class OmniVoiceEngine:
    """Cloned voices. The model (about 2 GB of GPU memory) loads on first use and stays loaded.

    Always generated from a saved clone prompt: OmniVoice's own "auto voice" skipped clauses of longer
    sentences when measured, and omitting the reference text would load a second model (Whisper).
    """

    def __init__(self, model_name: str, device: str) -> None:
        self._model_name = model_name
        self._device = device
        self._model = None
        self._load_lock = threading.Lock()
        self._run_lock = threading.Lock()

    @property
    def available(self) -> bool:
        return importlib.util.find_spec("omnivoice") is not None

    def _load(self):
        with self._load_lock:
            if self._model is None:
                import torch  # noqa: PLC0415 - optional dependency, loaded on first use
                from omnivoice import OmniVoice  # noqa: PLC0415

                dtype = torch.float16 if self._device.startswith(("cuda", "mps", "xpu")) else torch.float32
                self._model = OmniVoice.from_pretrained(
                    self._model_name, device_map=self._device, dtype=dtype
                )
            return self._model

    def create_prompt(self, reference_audio: Path, reference_text: str, output: Path) -> None:
        import torch  # noqa: PLC0415

        model = self._load()
        # Without inference_mode the encoder keeps its autograd graph, which does not fit on a 4 GB card.
        with self._run_lock, torch.inference_mode():
            prompt = model.create_voice_clone_prompt(ref_audio=str(reference_audio), ref_text=reference_text)
            prompt.save(str(output))
        _free_cache(torch)

    def synthesize(self, prompt: Path, text: str, speed: float) -> np.ndarray:
        import torch  # noqa: PLC0415
        from omnivoice import VoiceClonePrompt  # noqa: PLC0415

        model = self._load()
        loaded = VoiceClonePrompt.load(str(prompt))
        with self._run_lock, torch.inference_mode():
            audio = model.generate(text=text, voice_clone_prompt=loaded, speed=speed)
        result = np.asarray(audio[0], dtype=np.float32)
        _free_cache(torch)
        return result


def _free_cache(torch) -> None:
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

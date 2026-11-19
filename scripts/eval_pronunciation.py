"""Measure whether pronunciation scoring catches mistakes, using a synthetic test set.

For every item in the test set (default ``evalsets/pronunciation-synthetic-v1.yaml``) the TTS reads
the correct sentence and each deliberately mispronounced variant. Every clip is then scored against
the reference text exactly as ``POST /api/v1/pronunciation/evaluate`` would (same pipeline code).

Reported:
  detection rate    error clips where the target word is flagged (status != ok)
  type accuracy     ... and the flagged issue has the expected type
  false alarms      correct clips with any word flagged; plus, in error clips, other words flagged
  per error type    detection by mistake category
  repaired          error clips whose transcript equals the correct transcript (the recogniser
                    "fixed" the mistake, so no text-based scorer could see it)

Audio is cached per (TTS, voice, kana) under --cache, so re-scoring with another ASR model is fast.

    scripts/run-capped.sh 3500 python scripts/eval_pronunciation.py \
        --tts voicevox --model reazonspeech-zipformer-ja --out report.json
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import yaml

from japanese_ai.core.config import Settings
from japanese_ai.model_registry.registry import ModelRegistry
from japanese_ai.pipelines.pronunciation import heard_morae, reference_units
from japanese_ai.providers.base import SAMPLE_RATE, AudioClip, TranscribeOptions
from japanese_ai.providers.factory import ProviderPool
from japanese_ai.services.language.analyzer import JapaneseAnalyzer
from japanese_ai.services.pronunciation.scoring import score

ROOT = Path(__file__).resolve().parents[1]


def to_clip(wav: bytes) -> AudioClip:
    pcm = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            "pipe:0",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-f",
            "f32le",
            "pipe:1",
        ],
        input=wav,
        capture_output=True,
        check=True,
    ).stdout
    samples = np.frombuffer(pcm, dtype="<f4")
    # Real recordings start and end with a little silence; TTS output does not.
    pad = np.zeros(int(0.3 * SAMPLE_RATE), dtype=np.float32)
    return AudioClip(samples=np.concatenate([pad, samples, pad]))


class VoicevoxTTS:
    """VOICEVOX engine HTTP API (docker image voicevox/voicevox_engine). Reads hiragana as written."""

    def __init__(self, url: str, speaker: int) -> None:
        self.url = url.rstrip("/")
        self.speaker = speaker
        self.name = f"voicevox-{speaker}"

    def synth(self, kana: str) -> bytes:
        query_url = f"{self.url}/audio_query?" + urllib.parse.urlencode(
            {"text": kana, "speaker": self.speaker}
        )
        with urllib.request.urlopen(urllib.request.Request(query_url, method="POST"), timeout=60) as r:
            query = r.read()
        req = urllib.request.Request(
            f"{self.url}/synthesis?speaker={self.speaker}",
            data=query,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()


def cached(cache: Path, tts, kana: str) -> AudioClip:
    key = hashlib.sha256(f"{tts.name}|{kana}".encode()).hexdigest()[:20]
    path = cache / tts.name / f"{key}.wav"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(tts.synth(kana))
    return to_clip(path.read_bytes())


def judge(analyzer, reference_text: str, transcript: str, target: str | None):
    ref = reference_units(analyzer, reference_text)
    result = score(ref, heard_morae(analyzer, transcript))
    flagged = [w for w in result.words if w.status != "ok"]
    target_words = [w for w in result.words if w.text == target] if target else []
    others = [w for w in flagged if w.text != target]
    return result, target_words, others


async def run(args) -> dict:
    data = yaml.safe_load(Path(args.evalset).read_text("utf-8"))
    settings = Settings(_env_file=None, **({"models_dir": args.models_dir} if args.models_dir else {}))
    spec = ModelRegistry.load().get(args.model)
    if spec is None:
        sys.exit(f"unknown model {args.model}")
    provider = ProviderPool(settings).get(spec)
    usable, reason = provider.availability()
    if not usable:
        sys.exit(f"{args.model} unavailable: {reason}")
    analyzer = JapaneseAnalyzer()
    speakers = [int(s) for s in args.speakers.split(",")]
    rows = []

    for speaker in speakers:
        tts = VoicevoxTTS(args.voicevox_url, speaker)
        for item in data["items"]:
            correct_clip = cached(args.cache, tts, item["kana"])
            correct_text = (await provider.transcribe(correct_clip, TranscribeOptions(language="ja"))).text
            result, _, others = judge(analyzer, item["text"], correct_text, None)
            rows.append(
                {
                    "kind": "correct",
                    "voice": tts.name,
                    "id": item["id"],
                    "transcript": correct_text,
                    "overall": result.overall,
                    "false_alarm_words": [w.text for w in others],
                }
            )
            for error in item["errors"]:
                spoken = item["kana"].replace(error["from"], error["to"], 1)
                clip = cached(args.cache, tts, spoken)
                text = (await provider.transcribe(clip, TranscribeOptions(language="ja"))).text
                result, targets, others = judge(analyzer, item["text"], text, error["word"])
                types = sorted({i.type for w in targets for i in w.issues})
                rows.append(
                    {
                        "kind": "error",
                        "voice": tts.name,
                        "id": item["id"],
                        "word": error["word"],
                        "error_type": error["type"],
                        "spoken": spoken,
                        "transcript": text,
                        "correct_transcript": correct_text,
                        "detected": any(w.status != "ok" for w in targets),
                        "type_match": error["type"] in types,
                        "issue_types": types,
                        "overall": result.overall,
                        "other_words_flagged": [w.text for w in others],
                        "repaired": text == correct_text,
                    }
                )

    correct = [r for r in rows if r["kind"] == "correct"]
    errors = [r for r in rows if r["kind"] == "error"]
    by_type: dict[str, Counter] = defaultdict(Counter)
    for r in errors:
        by_type[r["error_type"]]["n"] += 1
        by_type[r["error_type"]]["detected"] += r["detected"]
        by_type[r["error_type"]]["type_match"] += r["type_match"]
        by_type[r["error_type"]]["repaired"] += r["repaired"]

    def pct(a, b):
        return round(100 * a / b, 1) if b else None

    return {
        "model": args.model,
        "voices": [f"voicevox-{s}" for s in speakers],
        "evalset": str(args.evalset),
        "correct_clips": len(correct),
        "error_clips": len(errors),
        "detection_rate": pct(sum(r["detected"] for r in errors), len(errors)),
        "type_accuracy": pct(sum(r["type_match"] for r in errors), len(errors)),
        "repaired_rate": pct(sum(r["repaired"] for r in errors), len(errors)),
        "false_alarm_rate_correct_clips": pct(
            sum(bool(r["false_alarm_words"]) for r in correct), len(correct)
        ),
        "collateral_rate_error_clips": pct(sum(bool(r["other_words_flagged"]) for r in errors), len(errors)),
        "mean_overall_correct": round(float(np.mean([r["overall"] for r in correct])), 1),
        "mean_overall_error": round(float(np.mean([r["overall"] for r in errors])), 1),
        "by_type": {
            t: {
                "n": c["n"],
                "detected_pct": pct(c["detected"], c["n"]),
                "type_match_pct": pct(c["type_match"], c["n"]),
                "repaired_pct": pct(c["repaired"], c["n"]),
            }
            for t, c in sorted(by_type.items())
        },
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evalset", default=ROOT / "evalsets" / "pronunciation-synthetic-v1.yaml", type=Path)
    parser.add_argument("--model", default="reazonspeech-zipformer-ja")
    parser.add_argument("--voicevox-url", default="http://127.0.0.1:50021")
    parser.add_argument("--speakers", default="3", help="comma-separated VOICEVOX speaker ids")
    parser.add_argument(
        "--cache", type=Path, default=Path.home() / ".local/share/japanese-ai-platform/eval/tts-cache"
    )
    parser.add_argument("--models-dir", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = asyncio.run(run(args))
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, ensure_ascii=False, indent=1))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), "utf-8")


if __name__ == "__main__":
    main()

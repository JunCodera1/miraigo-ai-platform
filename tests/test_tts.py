"""Text to speech: sentence splitting, voices, favourites, cached audio and who may fetch what."""

from __future__ import annotations

import numpy as np
import pytest

from japanese_ai.services.tts.engines import SAMPLE_RATE
from japanese_ai.services.tts.text import split_sentences
from tests.conftest import ADMIN_TOKEN, VALID_TOKEN, FakeASR, make_client, make_settings, wav_bytes


def tone(seconds: float = 0.5) -> np.ndarray:
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


class FakePresets:
    available = True

    def __init__(self):
        self.calls: list[tuple[int, str, float]] = []

    async def synthesize(self, style, text, speed):
        self.calls.append((style, text, speed))
        return tone()


class FakeClones:
    def __init__(self, available=True):
        self.available = available
        self.prompts: list[str] = []
        self.spoken: list[str] = []

    def create_prompt(self, reference_audio, reference_text, output):
        assert reference_audio.exists()
        self.prompts.append(reference_text)
        output.write_bytes(b"prompt")

    def synthesize(self, prompt, text, speed):
        assert prompt.read_bytes() == b"prompt"
        self.spoken.append(text)
        return tone()


@pytest.fixture
def api(tmp_path):
    client, container = make_client(make_settings(tts_dir=tmp_path / "tts"))
    container.tts.presets = FakePresets()
    container.tts.clones = FakeClones()
    with client:
        yield client, container


def bearer(token=VALID_TOKEN):
    return {"Authorization": f"Bearer {token}"}


def make_voice(client, name="Của tôi", **form):
    data = {"name": name, "consent": "true", "referenceText": "今日は天気がいいです", **form}
    return client.post(
        "/api/v1/tts/voices",
        headers=bearer(),
        data=data,
        files={"file": ("me.wav", wav_bytes(4.0), "audio/wav")},
    )


def test_text_is_split_into_sentences_and_long_ones_at_commas():
    assert split_sentences("今日は晴れです。明日は雨？\n本当ですか！") == [
        "今日は晴れです。",
        "明日は雨？",
        "本当ですか！",
    ]
    long = "あ" * 30 + "、" + "い" * 30 + "、" + "う" * 30 + "。"
    parts = split_sentences(long, max_chars=40)
    assert all(len(p) <= 40 for p in parts) and "".join(parts) == long
    assert split_sentences("あ" * 130, max_chars=60) == ["あ" * 60, "あ" * 60, "あ" * 10]
    assert split_sentences("  \n ") == []


def test_voices_need_a_token_and_list_presets_with_credits(api):
    client, _ = api
    assert client.get("/api/v1/tts/voices").status_code == 401
    data = client.get("/api/v1/tts/voices", headers=bearer()).json()["data"]
    assert data["cloneAvailable"] is True and data["maxChars"] == 400
    assert [v["kind"] for v in data["voices"]] == ["preset"] * 6 and data["voices"][0]["credit"].startswith(
        "VOICEVOX:"
    )


def test_synthesize_reads_each_sentence_and_caches_the_mp3(api):
    client, container = api
    body = {"text": "今日は晴れです。明日は雨です。", "voiceId": "vv-8", "speed": 1.1}
    first = client.post("/api/v1/tts/synthesize", headers=bearer(), json=body).json()["data"]
    assert first["sentences"] == 2 and first["cached"] is False and first["durationSeconds"] > 1.2
    assert [call[1] for call in container.tts.presets.calls] == ["今日は晴れです。", "明日は雨です。"]
    assert container.tts.presets.calls[0][0] == 8 and container.tts.presets.calls[0][2] == 1.1

    audio = client.get(first["audioPath"], headers=bearer())
    assert audio.status_code == 200 and audio.headers["content-type"] == "audio/mpeg"
    assert audio.content[:3] == b"ID3" or audio.content[0] == 0xFF

    again = client.post("/api/v1/tts/synthesize", headers=bearer(), json=body).json()["data"]
    assert (
        again["cached"] is True
        and again["audioId"] == first["audioId"]
        and len(container.tts.presets.calls) == 2
    )


def test_audio_belongs_to_its_owner(api):
    client, _ = api
    made = client.post(
        "/api/v1/tts/synthesize", headers=bearer(), json={"text": "こんにちは", "voiceId": "vv-2"}
    ).json()["data"]
    assert client.get(made["audioPath"], headers=bearer(ADMIN_TOKEN)).status_code == 404
    assert client.get("/api/v1/tts/audio/nope", headers=bearer()).status_code == 404


def test_synthesize_validation(api):
    client, _ = api
    post = lambda **kw: client.post("/api/v1/tts/synthesize", headers=bearer(), json=kw)  # noqa: E731
    assert post(text="あ" * 401, voiceId="vv-2").status_code == 422
    assert post(text="こんにちは", voiceId="vv-999").status_code == 404
    assert post(text="こんにちは", voiceId="../etc").status_code == 422
    assert post(text="   ", voiceId="vv-2").status_code == 422
    assert post(text="こんにちは", voiceId="clone-abc123").status_code == 404


def test_a_learner_saves_a_voice_uses_it_and_deletes_it(api):
    client, container = api
    assert make_voice(client, consent="false").status_code == 422
    made = make_voice(client)
    assert made.status_code == 201
    voice = made.json()["data"]
    assert voice["kind"] == "clone" and container.tts.clones.prompts == ["今日は天気がいいです"]

    listed = client.get("/api/v1/tts/voices", headers=bearer()).json()["data"]["voices"]
    assert listed[0]["id"] == voice["id"]
    assert all(
        v["id"] != voice["id"]
        for v in client.get("/api/v1/tts/voices", headers=bearer(ADMIN_TOKEN)).json()["data"]["voices"]
    )

    spoken = client.post(
        "/api/v1/tts/synthesize",
        headers=bearer(),
        json={"text": "おはよう。ありがとう。", "voiceId": voice["id"]},
    )
    assert spoken.status_code == 200 and container.tts.clones.spoken == ["おはよう。", "ありがとう。"]
    other = client.post(
        "/api/v1/tts/synthesize",
        headers=bearer(ADMIN_TOKEN),
        json={"text": "おはよう", "voiceId": voice["id"]},
    )
    assert other.status_code == 404

    assert client.delete(f"/api/v1/tts/voices/{voice['id']}", headers=bearer(ADMIN_TOKEN)).status_code == 404
    assert client.delete(f"/api/v1/tts/voices/{voice['id']}", headers=bearer()).status_code == 200
    assert (
        client.post(
            "/api/v1/tts/synthesize", headers=bearer(), json={"text": "おはよう", "voiceId": voice["id"]}
        ).status_code
        == 404
    )


def test_favourites_move_a_voice_to_the_top(api):
    client, _ = api
    assert (
        client.patch("/api/v1/tts/voices/vv-13", headers=bearer(), json={"favorite": True}).status_code == 200
    )
    assert (
        client.patch("/api/v1/tts/voices/vv-77", headers=bearer(), json={"favorite": True}).status_code == 404
    )
    voices = client.get("/api/v1/tts/voices", headers=bearer()).json()["data"]["voices"]
    assert voices[0]["id"] == "vv-13" and voices[0]["favorite"] is True
    assert (
        client.get("/api/v1/tts/voices", headers=bearer(ADMIN_TOKEN)).json()["data"]["voices"][0]["id"]
        == "vv-2"
    )


def test_saving_a_voice_rejects_bad_samples_and_respects_the_limit(api):
    client, container = api
    short = client.post(
        "/api/v1/tts/voices",
        headers=bearer(),
        data={"name": "x", "consent": "true", "referenceText": "あ"},
        files={"file": ("a.wav", wav_bytes(0.5), "audio/wav")},
    )
    assert short.status_code == 400
    silent = client.post(
        "/api/v1/tts/voices",
        headers=bearer(),
        data={"name": "x", "consent": "true", "referenceText": "あ"},
        files={"file": ("a.wav", wav_bytes(4.0, amplitude=0.0), "audio/wav")},
    )
    assert silent.status_code == 400
    junk = client.post(
        "/api/v1/tts/voices",
        headers=bearer(),
        data={"name": "x", "consent": "true"},
        files={"file": ("a.wav", b"not audio", "audio/wav")},
    )
    assert junk.status_code == 400
    assert not list((container.settings.tts_dir / "voices").rglob("meta.json"))  # nothing half-saved
    for _ in range(container.settings.tts_max_voices_per_user):
        assert make_voice(client).status_code == 201
    assert make_voice(client).status_code == 422


def test_without_the_voice_model_presets_work_and_clones_answer_503(api):
    client, container = api
    container.tts.clones = FakeClones(available=False)
    assert client.get("/api/v1/tts/voices", headers=bearer()).json()["data"]["cloneAvailable"] is False
    assert make_voice(client).status_code == 503
    assert (
        client.post(
            "/api/v1/tts/synthesize", headers=bearer(), json={"text": "こんにちは", "voiceId": "vv-2"}
        ).status_code
        == 200
    )


def test_the_reference_text_is_recognised_when_omitted(api):
    client, container = api
    primary = container.router.chain("asr")[0].id
    container.pool._instances[primary] = FakeASR(container.router.chain("asr")[0], text="認識された文章")
    response = client.post(
        "/api/v1/tts/voices",
        headers=bearer(),
        data={"name": "auto", "consent": "true"},
        files={"file": ("a.wav", wav_bytes(4.0), "audio/wav")},
    )
    assert response.status_code == 201 and container.tts.clones.prompts == ["認識された文章"]

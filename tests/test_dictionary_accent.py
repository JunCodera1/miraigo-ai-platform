"""Dictionary building and lookup, pitch patterns and their HTTP contract."""

import gzip
import json

import httpx

from japanese_ai.services.accent.engine import AccentEngine, pattern
from japanese_ai.services.dictionary.build import build
from tests.conftest import VALID_TOKEN, make_client, make_settings

JMDICT = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE JMdict [<!ENTITY v1 "Ichidan verb"><!ENTITY uk "word usually written using kana alone">]>
<JMdict>
<entry><ent_seq>2</ent_seq><k_ele><keb>食べる</keb><ke_pri>ichi1</ke_pri></k_ele><r_ele><reb>たべる</reb></r_ele>
<sense><pos>&v1;</pos><gloss>to eat</gloss></sense><sense><gloss>to live on</gloss></sense></entry>
<entry><ent_seq>3</ent_seq><k_ele><keb>日本</keb></k_ele><r_ele><reb>にっぽん</reb></r_ele><sense><gloss>Japan (formal)</gloss></sense></entry>
<entry><ent_seq>4</ent_seq><k_ele><keb>日本</keb></k_ele><r_ele><reb>にほん</reb></r_ele><sense><gloss>Japan</gloss></sense></entry>
<entry><ent_seq>5</ent_seq><k_ele><keb>武道</keb><ke_pri>ichi1</ke_pri></k_ele><r_ele><reb>ぶどう</reb></r_ele><sense><gloss>martial arts</gloss></sense></entry>
<entry><ent_seq>6</ent_seq><k_ele><keb>葡萄</keb></k_ele><r_ele><reb>ぶどう</reb></r_ele><sense><misc>&uk;</misc><gloss>grape</gloss></sense></entry>
</JMdict>
"""
WIKTIONARY = [
    {
        "word": "食べる",
        "lang_code": "ja",
        "pos": "verb",
        "pos_title": "Động từ",
        "senses": [{"glosses": ["Ăn."]}],
    },
    {"word": "食べる", "lang_code": "vi", "pos": "verb", "senses": [{"glosses": ["not Japanese"]}]},
]


def dictionary(tmp_path):
    jmdict, wiktionary, output = tmp_path / "j.gz", tmp_path / "w.gz", tmp_path / "dictionary.sqlite"
    with gzip.open(jmdict, "wt", encoding="utf-8") as file:
        file.write(JMDICT)
    with gzip.open(wiktionary, "wt", encoding="utf-8") as file:
        file.write("\n".join(json.dumps(item, ensure_ascii=False) for item in WIKTIONARY))
    assert build(jmdict, wiktionary, output) == {"entries": 5, "vietnamese": 1}
    return output


def get(client, path, **params):
    return client.get(path, params=params, headers={"Authorization": f"Bearer {VALID_TOKEN}"})


def test_lookup_returns_both_languages_and_prefers_the_matching_reading(tmp_path):
    with make_client(make_settings(dictionary_file=dictionary(tmp_path)))[0] as client:
        eat = get(client, "/api/v1/dictionary/lookup", term="食べる").json()["data"]
        japan = get(client, "/api/v1/dictionary/lookup", term="日本").json()["data"]
        unknown = get(client, "/api/v1/dictionary/lookup", term="ぬるぽ").json()["data"]
        grapes = get(client, "/api/v1/dictionary/lookup", term="ぶどう").json()["data"]

    assert grapes["entries"][0]["senses"][0]["gloss"] == ["grape"]
    assert eat["reading"] == "たべる"
    assert [item["gloss"] for item in eat["vietnamese"]] == ["Ăn."]
    # The second sense inherits the part of speech of the first.
    assert eat["entries"][0]["senses"][1] == {"pos": ["Ichidan verb"], "gloss": ["to live on"]}
    assert japan["entries"][0]["kana"] == [japan["reading"]]
    assert unknown["entries"] == [] and unknown["vietnamese"] == []


def test_lookup_without_an_installed_dictionary_says_so(tmp_path):
    with make_client(make_settings(dictionary_file=tmp_path / "missing.sqlite"))[0] as client:
        response = get(client, "/api/v1/dictionary/lookup", term="日本")
    assert response.status_code == 503
    assert response.json()["errorCode"] == "AI_FEATURE_DISABLED"


def levels(phrase):
    return "".join("H" if mora.high else "L" for mora in phrase.moras)


def test_pitch_patterns_follow_tokyo_accent():
    # 箸で: falls after the first mora. 橋を: after the second. 飴を: never falls.
    assert (levels(pattern(["ハ", "シ", "デ"], 1)), pattern(["ハ", "シ", "デ"], 1).drop) == ("HLL", 1)
    assert (levels(pattern(["ハ", "シ", "オ"], 2)), pattern(["ハ", "シ", "オ"], 2).drop) == ("LHL", 2)
    assert (levels(pattern(["ア", "メ", "オ"], 3)), pattern(["ア", "メ", "オ"], 3).drop) == ("LHH", None)


def test_accent_endpoint_without_an_engine_is_disabled():
    with make_client(make_settings())[0] as client:
        response = client.post(
            "/api/v1/language/accent", json={"text": "雨"}, headers={"Authorization": f"Bearer {VALID_TOKEN}"}
        )
    assert response.status_code == 503


async def _phrases(handler):
    engine = AccentEngine("http://engine", timeout_seconds=1, transport=httpx.MockTransport(handler))
    try:
        return await engine.phrases("雨")
    finally:
        await engine.aclose()


def test_engine_output_is_converted_and_failures_are_reported():
    import asyncio

    from japanese_ai.core.errors import AppError

    answer = [{"moras": [{"text": "ア"}, {"text": "メ"}], "accent": 1}]
    phrases = asyncio.run(_phrases(lambda request: httpx.Response(200, json=answer)))
    assert levels(phrases[0]) == "HL"
    try:
        asyncio.run(_phrases(lambda request: httpx.Response(500)))
    except AppError as error:
        assert error.status_code == 503
    else:
        raise AssertionError("expected an error")

"""Turns the downloaded dictionaries into one SQLite file.

Sources (both CC BY-SA, attribution required, see README):
JMdict by the Electronic Dictionary Research and Development Group (English glosses), and the Japanese
entries of the Vietnamese Wiktionary as extracted by wiktextract (Vietnamese glosses).
"""

from __future__ import annotations

import gzip
import json
import sqlite3
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

MAX_SENSES = 6
MAX_GLOSSES = 4
_COMMON_TAGS = {"news1", "ichi1", "spec1", "spec2", "gai1"}
_USUALLY_KANA = "word usually written using kana alone"  # the &uk; entity

SCHEMA = """
create table entries (id integer primary key, kanji text, kana text, senses text, common integer, usually_kana integer);
create table forms (form text, entry_id integer);
create table vietnamese (form text, reading text, pos text, gloss text);
create index forms_form on forms (form);
create index vietnamese_form on vietnamese (form);
"""


def jmdict_entries(path: Path) -> Iterator[tuple[int, list[str], list[str], list[dict], bool, bool]]:
    # The file defines its part-of-speech names as internal entities, so entity expansion is needed;
    # expat itself refuses amplification attacks.
    with gzip.open(path, "rb") as stream:
        for _, element in ET.iterparse(stream):  # noqa: S314
            if element.tag != "entry":
                continue
            kanji = [node.text or "" for node in element.findall("k_ele/keb")]
            kana = [node.text or "" for node in element.findall("r_ele/reb")]
            common = any(
                node.text in _COMMON_TAGS for node in element.iter() if node.tag in ("ke_pri", "re_pri")
            )
            first = element.find("sense")
            usually_kana = first is not None and any(
                node.text == _USUALLY_KANA for node in first.findall("misc")
            )
            senses, pos = [], []
            for sense in element.findall("sense")[:MAX_SENSES]:
                # A sense without its own part of speech keeps the previous one.
                pos = [node.text or "" for node in sense.findall("pos")] or pos
                gloss = [node.text or "" for node in sense.findall("gloss")][:MAX_GLOSSES]
                if gloss:
                    senses.append({"pos": pos, "gloss": gloss})
            yield int(element.findtext("ent_seq", "0")), kanji, kana, senses, common, usually_kana
            element.clear()


def vietnamese_rows(path: Path) -> Iterator[tuple[str, str, str, str]]:
    """(form, reading, part of speech, gloss) of Japanese words explained in Vietnamese."""
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            entry = json.loads(line)
            if entry.get("lang_code") != "ja" or entry.get("pos") in ("romanization", "character"):
                continue
            glosses = [
                gloss.strip()
                for sense in entry.get("senses", [])
                for gloss in sense.get("glosses", [])[:1]
                if gloss.strip()
            ][:MAX_SENSES]
            if not glosses:
                continue
            reading = ""
            for form in entry.get("forms", []):
                if "canonical" in form.get("tags", []) and form.get("ruby"):
                    text = form.get("form", "")
                    for base, ruby in form["ruby"]:
                        text = text.replace(base, ruby, 1)
                    reading = text.replace(" ", "")
                    break
            for gloss in glosses:
                yield entry["word"], reading, entry.get("pos_title") or entry.get("pos", ""), gloss


def build(jmdict: Path, wiktionary: Path | None, output: Path) -> dict[str, int]:
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.with_suffix(".building")
    staging.unlink(missing_ok=True)
    database = sqlite3.connect(staging)
    counts = {"entries": 0, "vietnamese": 0}
    with database:
        database.executescript(SCHEMA)
        for entry_id, kanji, kana, senses, common, usually_kana in jmdict_entries(jmdict):
            database.execute(
                "insert into entries values (?, ?, ?, ?, ?, ?)",
                (
                    entry_id,
                    json.dumps(kanji, ensure_ascii=False),
                    json.dumps(kana, ensure_ascii=False),
                    json.dumps(senses, ensure_ascii=False),
                    int(common),
                    int(usually_kana),
                ),
            )
            database.executemany(
                "insert into forms values (?, ?)", [(form, entry_id) for form in {*kanji, *kana}]
            )
            counts["entries"] += 1
        if wiktionary:
            for row in vietnamese_rows(wiktionary):
                database.execute("insert into vietnamese values (?, ?, ?, ?)", row)
                counts["vietnamese"] += 1
    database.close()
    staging.replace(output)
    return counts

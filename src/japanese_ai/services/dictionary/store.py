"""Read access to the SQLite dictionary built by ``build.py``."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from japanese_ai.services.language import kana

MAX_ENTRIES = 3
ATTRIBUTION = "JMdict © EDRDG (CC BY-SA 4.0); Wiktionary tiếng Việt (CC BY-SA)"


@dataclass(frozen=True)
class Sense:
    pos: list[str]
    gloss: list[str]


@dataclass(frozen=True)
class Entry:
    kanji: list[str]
    kana: list[str]
    senses: list[Sense]
    common: bool


class Dictionary:
    def __init__(self, path: Path) -> None:
        self.path = path

    @property
    def available(self) -> bool:
        return self.path.is_file()

    def _connect(self) -> sqlite3.Connection:
        # A connection per lookup keeps this safe to call from worker threads.
        return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)

    def entries(self, term: str, reading: str | None, written: str | None = None) -> list[Entry]:
        """Entries for ``term``, best first. ``written`` is the usual kanji spelling of a word seen in kana."""
        database = self._connect()
        try:
            rows = database.execute(
                "select e.id, e.kanji, e.kana, e.senses, e.common, e.usually_kana from forms f join entries e on e.id = f.entry_id "
                "where f.form = ? order by e.id",
                (term,),
            ).fetchall()
        finally:
            database.close()
        wanted = kana.to_hiragana(reading) if reading else None

        def rank(row: tuple) -> tuple:
            kanji, readings = json.loads(row[1]), json.loads(row[2])
            same_reading = wanted in {kana.to_hiragana(item) for item in readings}
            # A word seen in kana is more likely one normally written that way: ぶどう is grapes, not 武道.
            written_here = term in kanji or not kanji or bool(row[5])
            return (not same_reading, written not in kanji, not written_here, not row[4], row[0])

        return [
            Entry(
                kanji=json.loads(row[1]),
                kana=json.loads(row[2]),
                senses=[Sense(**sense) for sense in json.loads(row[3])],
                common=bool(row[4]),
            )
            for row in sorted(rows, key=rank)[:MAX_ENTRIES]
        ]

    def vietnamese(self, term: str, reading: str | None) -> list[tuple[str, str]]:
        """(part of speech, gloss) pairs; entries with a different reading are left out when one matches."""
        database = self._connect()
        try:
            rows = database.execute(
                "select reading, pos, gloss from vietnamese where form = ?", (term,)
            ).fetchall()
        finally:
            database.close()
        wanted = kana.to_hiragana(reading) if reading else None
        matching = [row for row in rows if row[0] and kana.to_hiragana(row[0]) == wanted]
        return list(dict.fromkeys((row[1], row[2]) for row in matching or rows))[:6]

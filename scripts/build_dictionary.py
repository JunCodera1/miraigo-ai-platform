"""Download JMdict and the Vietnamese Wiktionary extract and build the dictionary the platform reads.

python scripts/build_dictionary.py            # download if missing, then build
"""

from __future__ import annotations

import argparse
import shutil
import urllib.request
from pathlib import Path

from japanese_ai.core.config import Settings
from japanese_ai.services.dictionary.build import build

SOURCES = {
    "JMdict_e.gz": "http://ftp.edrdg.org/pub/Nihongo/JMdict_e.gz",
    "viwiktionary.jsonl.gz": "https://kaikki.org/viwiktionary/raw-wiktextract-data.jsonl.gz",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Settings().dictionary_file)
    args = parser.parse_args()
    downloads = args.output.parent / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    for name, url in SOURCES.items():
        target = downloads / name
        if target.exists():
            continue
        print(f"Downloading {url}")
        partial = target.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=300) as response, partial.open("wb") as file:
            shutil.copyfileobj(response, file)
        partial.replace(target)
    counts = build(downloads / "JMdict_e.gz", downloads / "viwiktionary.jsonl.gz", args.output)
    print(f"Built {args.output}: {counts}")


if __name__ == "__main__":
    main()

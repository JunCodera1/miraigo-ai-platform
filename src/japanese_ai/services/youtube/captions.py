"""Japanese captions of a YouTube video, shaped into lines that are practical to shadow.

YouTube has no official API for downloading other people's captions. This uses the unofficial
``youtube-transcript-api`` library, which is against YouTube's Terms of Service and can break or be
blocked at any time. It is therefore disabled unless ``JAI_YOUTUBE_CAPTIONS_ENABLED=true``.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from japanese_ai.core import errors
from japanese_ai.core.errors import AppError

# Lines must stay well under the pronunciation endpoint's 30 s recording limit.
MAX_MERGED_SECONDS = 8.0
MAX_MERGED_CHARS = 40
MAX_MERGE_GAP_SECONDS = 0.6
MIN_LINE_SECONDS = 0.2

_SENTENCE_END = tuple("。！？!?…")
# Sound descriptions such as [音楽] or ［拍手］ and music notes are not speech.
_NOISE = re.compile(r"\[[^\]]*\]|［[^］]*］|[♪♫♬]")
_ASCII_EDGE = re.compile(r"[A-Za-z0-9]")
# Learner channels often write the reading after a word, e.g. 自体（じたい） or 撮（と）る. Kept in the text,
# it would be shown twice and be expected twice when scoring pronunciation.
_INLINE_READING = re.compile(
    r"(?<=[\u3400-\u9fff々A-Za-z0-9０-９Ａ-Ｚａ-ｚ])[（(][ぁ-ゖァ-ヺー・\s]+[)）]"
)
# Laughter and similar stage directions are not spoken.
_STAGE_DIRECTION = re.compile(r"[（(](?:笑|笑い|拍手|音楽)[)）]")


@dataclass(frozen=True)
class Snippet:
    text: str
    start: float
    duration: float


@dataclass(frozen=True)
class Line:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Captions:
    language: str
    is_auto_generated: bool
    lines: tuple[Line, ...]


def clean_text(text: str) -> str:
    text = _NOISE.sub(" ", text.replace("\u200b", ""))
    text = _INLINE_READING.sub("", _STAGE_DIRECTION.sub(" ", text))
    parts = text.split()
    return _join_all(parts)


def _join(left: str, right: str) -> str:
    """Japanese is written without spaces; keep one only between two Latin words/numbers."""
    if not left or not right:
        return left or right
    needs_space = _ASCII_EDGE.match(left[-1]) and _ASCII_EDGE.match(right[0])
    return f"{left} {right}" if needs_space else left + right


def _join_all(parts: Iterable[str]) -> str:
    joined = ""
    for part in parts:
        joined = _join(joined, part)
    return joined


def to_lines(snippets: Iterable[Snippet], *, merge: bool) -> list[Line]:
    """Clean snippets, remove overlaps and (for auto captions) merge fragments into sentences."""
    cleaned = [
        Snippet(clean_text(s.text), s.start, s.duration)
        for s in sorted(snippets, key=lambda s: s.start)
    ]
    cleaned = [s for s in cleaned if s.text]

    lines: list[Line] = []
    for i, s in enumerate(cleaned):
        end = s.start + s.duration
        # Auto captions "roll": each one stays on screen after the next has started.
        if i + 1 < len(cleaned):
            end = min(end, cleaned[i + 1].start)
        end = max(end, s.start + MIN_LINE_SECONDS)
        line = Line(round(s.start, 3), round(end, 3), s.text)

        previous = lines[-1] if lines else None
        if (
            merge
            and previous
            and not previous.text.endswith(_SENTENCE_END)
            and line.start - previous.end <= MAX_MERGE_GAP_SECONDS
            and line.end - previous.start <= MAX_MERGED_SECONDS
            and len(previous.text) + len(line.text) <= MAX_MERGED_CHARS
        ):
            lines[-1] = Line(previous.start, line.end, _join(previous.text, line.text))
        else:
            lines.append(line)
    return lines


def fetch_japanese_captions(video_id: str) -> Captions:
    """Blocking call to YouTube. Prefers captions written by a person over auto-generated ones."""
    try:
        import youtube_transcript_api as yt
    except ImportError as exc:  # optional dependency
        raise AppError(
            errors.PROVIDER_UNAVAILABLE,
            "Caption support is not installed (pip install '.[youtube]').",
            503,
        ) from exc

    try:
        available = yt.YouTubeTranscriptApi().list(video_id)
        try:
            transcript = available.find_manually_created_transcript(["ja"])
        except yt.NoTranscriptFound:
            transcript = available.find_generated_transcript(["ja"])
        fetched = transcript.fetch()
    except (yt.NoTranscriptFound, yt.TranscriptsDisabled) as exc:
        raise AppError(errors.CAPTIONS_NOT_FOUND, "This video has no Japanese captions.", 404) from exc
    except yt.VideoUnavailable as exc:
        raise AppError(errors.VIDEO_UNAVAILABLE, "This video is not available.", 404) from exc
    except (yt.RequestBlocked, yt.IpBlocked) as exc:
        raise AppError(
            errors.CAPTIONS_BLOCKED, "YouTube is blocking caption requests from this server.", 503
        ) from exc
    except Exception as exc:  # network failures and changes on YouTube's side
        raise AppError(errors.PROVIDER_UNAVAILABLE, "Could not read captions from YouTube.", 502) from exc

    snippets = [Snippet(s.text, float(s.start), float(s.duration)) for s in fetched]
    lines = to_lines(snippets, merge=transcript.is_generated)
    if not lines:
        raise AppError(errors.CAPTIONS_NOT_FOUND, "This video has no Japanese captions.", 404)
    return Captions(transcript.language_code, bool(transcript.is_generated), tuple(lines))


class CaptionCache:
    """Small TTL cache so replaying a video does not hit YouTube again."""

    def __init__(
        self,
        fetch: Callable[[str], Captions] = fetch_japanese_captions,
        *,
        max_entries: int = 64,
        ttl_seconds: float = 3600.0,
    ) -> None:
        self.fetch = fetch
        self._max_entries = max_entries
        self._ttl = ttl_seconds
        self._entries: OrderedDict[str, tuple[float, Captions]] = OrderedDict()

    def lookup(self, video_id: str) -> Captions | None:
        entry = self._entries.get(video_id)
        if entry is None or time.monotonic() - entry[0] > self._ttl:
            return None
        self._entries.move_to_end(video_id)
        return entry[1]

    def store(self, video_id: str, captions: Captions) -> None:
        self._entries[video_id] = (time.monotonic(), captions)
        self._entries.move_to_end(video_id)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

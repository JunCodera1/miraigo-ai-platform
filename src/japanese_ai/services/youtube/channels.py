"""Latest videos of a fixed list of channels, read from YouTube's public RSS feeds (no API key).

Only configured channels can be requested, so the server never fetches an address chosen by a client.
A feed holds the 15 most recent uploads.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

import httpx
import yaml
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from japanese_ai.core import errors
from japanese_ai.core.errors import AppError

FEED_URL = "https://www.youtube.com/feeds/videos.xml"
DEFAULT_CHANNELS_FILE = Path(__file__).with_name("channels.yaml")
MAX_FEED_BYTES = 2_000_000
_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}

Category = Literal["podcast", "daily", "lesson", "news"]
Level = Literal["N5-N4", "N3-N2", "N2-N1"]


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    description: str
    captions: Literal["manual", "auto"]
    category: Category
    level: Level


@dataclass(frozen=True)
class Video:
    video_id: str
    title: str
    published_at: str
    views: int | None = None
    is_short: bool = False

    @property
    def thumbnail_url(self) -> str:
        return f"https://i.ytimg.com/vi/{self.video_id}/mqdefault.jpg"


def load_channels(path: Path | None = None) -> tuple[Channel, ...]:
    data = yaml.safe_load((path or DEFAULT_CHANNELS_FILE).read_text(encoding="utf-8")) or {}
    channels = []
    for item in data.get("channels", []):
        channel = Channel(
            id=str(item["id"]),
            name=str(item["name"]),
            description=str(item.get("description", "")),
            captions="auto" if item.get("captions") == "auto" else "manual",
            category=item.get("category"),
            level=item.get("level"),
        )
        if not (channel.id.startswith("UC") and len(channel.id) == 24):
            raise ValueError(f"Invalid YouTube channel id: {channel.id!r}")
        if channel.category not in get_args(Category) or channel.level not in get_args(Level):
            raise ValueError(f"Channel {channel.id} needs a known category and level")
        channels.append(channel)
    return tuple(channels)


def parse_feed(xml: bytes) -> tuple[Video, ...]:
    if len(xml) > MAX_FEED_BYTES:
        raise ValueError("Unexpected feed content")
    videos = []
    # A feed never declares a DTD; refusing one rules out entity-expansion tricks.
    for entry in ElementTree.fromstring(xml, forbid_dtd=True).findall("a:entry", _NS):
        video_id = entry.findtext("yt:videoId", default="", namespaces=_NS)
        title = entry.findtext("a:title", default="", namespaces=_NS).strip()
        published = entry.findtext("a:published", default="", namespaces=_NS)
        if len(video_id) != 11 or not title:
            continue
        link = entry.find("a:link", _NS)
        statistics = entry.find(".//media:statistics", _NS)
        views = statistics.get("views", "") if statistics is not None else ""
        videos.append(
            Video(
                video_id,
                title,
                published,
                views=int(views) if views.isdigit() else None,
                # The feed links Shorts to their own address; that is the only way it tells them apart.
                is_short=link is not None and "/shorts/" in link.get("href", ""),
            )
        )
    return tuple(videos)


class ChannelDirectory:
    def __init__(
        self,
        channels: tuple[Channel, ...],
        *,
        timeout_seconds: float = 20.0,
        ttl_seconds: float = 1800.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.channels = channels
        self._ttl = ttl_seconds
        self._client = httpx.AsyncClient(timeout=timeout_seconds, transport=transport)
        self._cache: dict[str, tuple[float, tuple[Video, ...]]] = {}

    async def videos(self, channel_id: str) -> tuple[Video, ...]:
        if all(channel.id != channel_id for channel in self.channels):
            raise AppError(errors.NOT_FOUND, "Unknown channel.", 404)

        cached = self._cache.get(channel_id)
        if cached and time.monotonic() - cached[0] <= self._ttl:
            return cached[1]
        try:
            response = await self._client.get(FEED_URL, params={"channel_id": channel_id})
            response.raise_for_status()
            videos = parse_feed(response.content)
        except (httpx.HTTPError, ElementTree.ParseError, DefusedXmlException, ValueError) as exc:
            if cached:  # an older list is better than none
                return cached[1]
            raise AppError(
                errors.PROVIDER_UNAVAILABLE, "Could not read the channel from YouTube.", 502
            ) from exc
        self._cache[channel_id] = (time.monotonic(), videos)
        return videos

    async def aclose(self) -> None:
        await self._client.aclose()

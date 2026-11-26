from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Path, Query, Request

from japanese_ai.core import errors
from japanese_ai.core.envelope import ApiResponse, success
from japanese_ai.core.errors import AppError
from japanese_ai.gateway.deps import ContainerDep, PrincipalDep
from japanese_ai.gateway.schemas import CaptionLineOut, CaptionsOut, ChannelOut, ChannelVideoOut

router = APIRouter(prefix="/api/v1/youtube", tags=["youtube"])

VideoId = Annotated[str, Query(alias="videoId", pattern=r"^[A-Za-z0-9_-]{11}$")]


@router.get("/captions", summary="Japanese caption lines of a YouTube video (disabled by default)")
async def captions(
    request: Request, video_id: VideoId, container: ContainerDep, _: PrincipalDep
) -> ApiResponse[CaptionsOut]:
    settings = container.settings
    if not settings.youtube_captions_enabled:
        raise AppError(errors.FEATURE_DISABLED, "YouTube captions are disabled on this server.", 403)

    cache = container.captions
    result = cache.lookup(video_id)
    if result is None:
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(cache.fetch, video_id), settings.youtube_timeout_seconds
            )
        except TimeoutError as exc:
            raise AppError(errors.PROVIDER_TIMEOUT, "YouTube did not answer in time.", 504) from exc
        cache.store(video_id, result)

    return success(
        request,
        CaptionsOut(
            video_id=video_id,
            language=result.language,
            is_auto_generated=result.is_auto_generated,
            lines=[
                CaptionLineOut(
                    start=line.start, end=line.end, text=line.text, translation=line.translation
                )
                for line in result.lines
            ],
        ),
    )


@router.get("/channels", summary="Channels offered for shadowing")
async def channels(
    request: Request, container: ContainerDep, _: PrincipalDep
) -> ApiResponse[list[ChannelOut]]:
    return success(
        request,
        [
            ChannelOut(
                id=c.id,
                name=c.name,
                description=c.description,
                captions=c.captions,
                category=c.category,
                level=c.level,
            )
            for c in container.channels.channels
        ],
    )


@router.get("/channels/{channelId}/videos", summary="Latest videos of a listed channel")
async def channel_videos(
    request: Request,
    channel_id: Annotated[str, Path(alias="channelId", pattern=r"^UC[A-Za-z0-9_-]{22}$")],
    container: ContainerDep,
    _: PrincipalDep,
) -> ApiResponse[list[ChannelVideoOut]]:
    videos = await container.channels.videos(channel_id)
    return success(
        request,
        [
            ChannelVideoOut(
                video_id=v.video_id,
                title=v.title,
                published_at=v.published_at,
                thumbnail_url=v.thumbnail_url,
                views=v.views,
                is_short=v.is_short,
            )
            for v in videos
        ],
    )

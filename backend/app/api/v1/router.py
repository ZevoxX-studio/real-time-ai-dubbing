"""Все эндпоинты API: создание перевода, SSE, Range-стрим, аудио, экспорт."""

from __future__ import annotations

import asyncio
import mimetypes
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import get_session
from app.models.dubbing import DubbingStatus, DubbingTrack
from app.models.video import Video, VideoStatus
from app.realtime.pubsub import pubsub_service
from app.schemas.video import (
    DubbingCreateRequest,
    DubbingCreateResponse,
    DubbingStatusResponse,
    DubbingTrackOut,
    VideoOut,
)
from app.services.audio import AudioError, audio_service
from app.services.ytdlp import (
    YtDlpError,
    detect_platform,
    extract_external_id,
    ytdlp_service,
)
from app.workers.tasks import process_video

log = get_logger(__name__)
api_router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]

ExportFormat = Literal["mp4", "mp3", "srt"]


def _events_url(track_id: int) -> str:
    return f"{settings.api_v1_prefix}/dubbing/{track_id}/events"


def _stream_url(video_id: int) -> str:
    return f"{settings.api_v1_prefix}/videos/{video_id}/stream"


def _audio_url(track_id: int, filename: str) -> str:
    return f"{settings.api_v1_prefix}/dubbing/{track_id}/audio/{filename}"


def _track_dir(video_id: int, track_id: int) -> Path:
    return settings.media_root / str(video_id) / str(track_id)


def _serialize_track(track: DubbingTrack) -> DubbingTrackOut:
    """Собирает DubbingTrackOut со ссылками на аудио для каждого чанка."""
    ready_segments = [
        {
            "segment_index": seg.segment_index,
            "start_time": seg.start_time,
            "end_time": seg.end_time,
            "original_text": seg.original_text,
            "translated_text": seg.translated_text,
            "is_ready": seg.is_ready,
            "audio_url": (
                _audio_url(track.id, f"segment_{seg.segment_index:05d}.mp3")
                if seg.is_ready
                else None
            ),
        }
        for seg in sorted(track.segments, key=lambda s: s.segment_index)
    ]
    return DubbingTrackOut(
        id=track.id,
        video_id=track.video_id,
        target_language=track.target_language,
        voice_preset=track.voice_preset,
        status=track.status,  # type: ignore[arg-type]
        full_audio_url=(
            _audio_url(track.id, "full_audio_loud.mp3")
            if track.status == DubbingStatus.COMPLETED.value
            else None
        ),
        error_message=track.error_message,
        created_at=track.created_at,
        segments=ready_segments,  # type: ignore[arg-type]
    )


async def _get_track_or_404(session: AsyncSession, track_id: int) -> DubbingTrack:
    track = await session.get(DubbingTrack, track_id)
    if track is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Дорожка перевода не найдена",
        )
    return track


@api_router.post(
    "/dubbing",
    response_model=DubbingCreateResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["dubbing"],
)
async def create_dubbing(
    payload: DubbingCreateRequest,
    session: SessionDep,
) -> DubbingCreateResponse:
    """Создаёт задачу перевода или возвращает готовую из кеша."""
    platform = detect_platform(str(payload.url))
    external_id = extract_external_id(str(payload.url))

    existing = await session.execute(
        select(Video).where(
            Video.platform == platform,
            Video.external_video_id == external_id,
        )
    )
    video = existing.scalar_one_or_none()
    cached = False

    if video is not None:
        for track in video.dubbing_tracks:
            if (
                track.target_language == payload.target_language
                and track.voice_preset == payload.voice_preset
                and track.status
                in (
                    DubbingStatus.PROCESSING.value,
                    DubbingStatus.COMPLETED.value,
                )
            ):
                log.info("dubbing.cache.hit", video_id=video.id, track_id=track.id)
                return DubbingCreateResponse(
                    video=VideoOut.model_validate(video),
                    track=_serialize_track(track),
                    events_url=_events_url(track.id),
                    stream_url=_stream_url(video.id),
                    cached=True,
                )

    title: str | None = None
    duration: float | None = None
    thumbnail: str | None = None
    try:
        meta = await ytdlp_service.fetch_metadata(str(payload.url))
        title, duration, thumbnail = meta.title, meta.duration, meta.thumbnail_url
    except YtDlpError as exc:
        log.warning("dubbing.metadata.failed", error=str(exc))

    if video is None:
        video = Video(
            platform=platform,
            external_video_id=external_id,
            original_url=str(payload.url),
            title=title,
            duration=duration,
            thumbnail_url=thumbnail,
            status=VideoStatus.QUEUED.value,
        )
        session.add(video)
        await session.flush()
    else:
        video.title = title or video.title
        video.duration = duration or video.duration
        video.thumbnail_url = thumbnail or video.thumbnail_url
        video.original_url = str(payload.url)

    track = DubbingTrack(
        video_id=video.id,
        target_language=payload.target_language,
        voice_preset=payload.voice_preset,
        status=DubbingStatus.PROCESSING.value,
    )
    session.add(track)
    await session.flush()
    await session.commit()
    await session.refresh(video)
    await session.refresh(track)

    process_video.delay(video.id, track.id)
    log.info("dubbing.queued", video_id=video.id, track_id=track.id)

    return DubbingCreateResponse(
        video=VideoOut.model_validate(video),
        track=_serialize_track(track),
        events_url=_events_url(track.id),
        stream_url=_stream_url(video.id),
        cached=cached,
    )


@api_router.get(
    "/dubbing/{track_id}",
    response_model=DubbingTrackOut,
    tags=["dubbing"],
)
async def get_dubbing(track_id: int, session: SessionDep) -> DubbingTrackOut:
    """Возвращает дорожку с сегментами и ссылками на аудио."""
    track = await _get_track_or_404(session, track_id)
    return _serialize_track(track)


@api_router.get(
    "/dubbing/{track_id}/status",
    response_model=DubbingStatusResponse,
    tags=["dubbing"],
)
async def get_dubbing_status(
    track_id: int, session: SessionDep
) -> DubbingStatusResponse:
    """Краткий статус дорожки для опроса без SSE."""
    track = await _get_track_or_404(session, track_id)
    video = await session.get(Video, track.video_id)
    total = len(track.segments)
    ready = sum(1 for s in track.segments if s.is_ready)
    percent = (
        100.0
        if track.status == DubbingStatus.COMPLETED.value
        else ((ready / total) * 100.0 if total else 0.0)
    )
    return DubbingStatusResponse(
        video_id=track.video_id,
        track_id=track.id,
        video_status=video.status if video else "unknown",
        track_status=track.status,
        segments_total=total,
        segments_ready=ready,
        progress_percent=round(percent, 2),
        full_audio_url=(
            _audio_url(track.id, "full_audio_loud.mp3")
            if track.status == DubbingStatus.COMPLETED.value
            else None
        ),
    )


@api_router.get("/dubbing/{track_id}/events", tags=["dubbing"])
async def dubbing_events(
    track_id: int,
    request: Request,
    session: SessionDep,
) -> StreamingResponse:
    """SSE-поток: прогресс пайплайна и готовность каждого чанка."""
    track = await _get_track_or_404(session, track_id)
    resolved_id = track.id

    async def event_stream() -> AsyncIterator[str]:
        yield ": connected\n\n"
        try:
            async for event in pubsub_service.subscribe(resolved_id):
                if await request.is_disconnected():
                    break
                yield event.to_sse()
                if event.type in ("track.completed", "track.failed"):
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("sse.stream.failed", track_id=resolved_id)
            yield 'event: error\ndata: {"detail":"stream error"}\n\n'
        finally:
            yield "event: stream.end\ndata: {}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@api_router.get("/videos/{video_id}/stream", tags=["stream"])
async def stream_video(
    video_id: int,
    request: Request,
    session: SessionDep,
) -> StreamingResponse:
    """Проксирует видеопоток от yt-dlp с поддержкой Range (206)."""
    video = await session.get(Video, video_id)
    if video is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Видео не найдено"
        )

    try:
        stream_url = await ytdlp_service.resolve_video_stream_url(video.original_url)
    except YtDlpError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
        ) from exc

    client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=15.0, read=None, write=15.0, pool=15.0),
        follow_redirects=True,
        headers={
            "User-Agent": settings.yt_user_agent,
            "Referer": video.original_url,
        },
        proxy=settings.yt_proxy_url,
    )

    upstream_headers: dict[str, str] = {}
    range_header = request.headers.get("range")
    if range_header:
        upstream_headers["Range"] = range_header

    try:
        upstream = await client.send(
            client.build_request("GET", stream_url, headers=upstream_headers),
            stream=True,
        )
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Видеопоток недоступен: {exc}",
        ) from exc

    upstream_status = upstream.status_code
    if upstream_status not in (200, 206):
        body = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Источник вернул {upstream_status}: {body[:200]!r}",
        )

    response_headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
    }
    for header in ("content-length", "content-range", "content-type"):
        value = upstream.headers.get(header)
        if value:
            response_headers[header.title()] = value
    response_headers.setdefault("Content-Type", "video/mp4")

    async def body_stream() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_bytes(settings.stream_chunk_size):
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        body_stream(),
        status_code=upstream_status,
        media_type=response_headers["Content-Type"],
        headers=response_headers,
    )


@api_router.get("/dubbing/{track_id}/audio/{filename}", tags=["audio"])
async def get_audio_chunk(
    track_id: int,
    filename: str,
    session: SessionDep,
) -> FileResponse:
    """Отдаёт готовый чанк или итоговую дорожку (защита от path traversal)."""
    track = await _get_track_or_404(session, track_id)
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Некорректное имя файла"
        )

    base_dir = _track_dir(track.video_id, track.id)
    candidates = [
        base_dir / safe_name,
        base_dir / "chunks" / safe_name,
        base_dir / "chunks" / "fitted" / safe_name,
    ]
    target = next((p for p in candidates if p.exists() and p.is_file()), None)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Аудио не найдено"
        )

    media_type = mimetypes.guess_type(target.name)[0] or "audio/mpeg"
    return FileResponse(
        path=target,
        media_type=media_type,
        filename=target.name,
        headers={"Accept-Ranges": "bytes", "Cache-Control": "public, max-age=3600"},
    )


@api_router.get("/dubbing/{track_id}/export", tags=["export"])
async def export_dubbing(
    track_id: int,
    session: SessionDep,
    format: ExportFormat = Query(default="mp3", description="mp4 | mp3 | srt"),
) -> FileResponse:
    """Экспорт: MP4 с вшитой дорожкой, MP3 или SRT-субтитры."""
    track = await _get_track_or_404(session, track_id)
    if track.status != DubbingStatus.COMPLETED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Дорожка ещё не готова к экспорту",
        )

    video = await session.get(Video, track.video_id)
    if video is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Видео не найдено"
        )

    base_dir = _track_dir(track.video_id, track.id)
    export_dir = base_dir / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)

    if format == "srt":
        segments = sorted(track.segments, key=lambda s: s.segment_index)
        rows = [
            (s.start_time, s.end_time, s.translated_text or s.original_text)
            for s in segments
        ]
        srt_path = await audio_service.export_srt(
            rows, export_dir / "subtitles_ru.srt"
        )
        return FileResponse(
            path=srt_path,
            media_type="application/x-subrip",
            filename=srt_path.name,
            headers={
                "Content-Disposition": f'attachment; filename="{srt_path.name}"'
            },
        )

    if not track.full_audio_path:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Итоговая дорожка отсутствует",
        )
    dub_track = Path(track.full_audio_path)
    if not dub_track.exists():
        raise HTTPException(
            status_code=status.HTTP_410_GONE, detail="Файл итоговой дорожки удалён"
        )

    if format == "mp3":
        mp3_path = await audio_service.export_mp3(
            dub_track, export_dir / "dubbing_ru.mp3"
        )
        return FileResponse(
            path=mp3_path,
            media_type="audio/mpeg",
            filename=mp3_path.name,
            headers={
                "Content-Disposition": f'attachment; filename="{mp3_path.name}"'
            },
        )

    source_video = base_dir / "source_video.mp4"
    if not source_video.exists():
        try:
            source_video = await ytdlp_service.download_video(
                video.original_url, base_dir
            )
        except YtDlpError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
            ) from exc

    try:
        mp4_path = await audio_service.mux_video_with_dub(
            source_video,
            dub_track,
            export_dir / "dubbing_ru.mp4",
            original_volume=0.15,
            dub_volume=1.0,
        )
    except AudioError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc

    return FileResponse(
        path=mp4_path,
        media_type="video/mp4",
        filename=mp4_path.name,
        headers={"Content-Disposition": f'attachment; filename="{mp4_path.name}"'},
    )


@api_router.delete(
    "/dubbing/{track_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["dubbing"],
)
async def delete_dubbing(track_id: int, session: SessionDep) -> Response:
    """Удаляет дорожку перевода вместе с сегментами (каскадом)."""
    track = await _get_track_or_404(session, track_id)
    await session.delete(track)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

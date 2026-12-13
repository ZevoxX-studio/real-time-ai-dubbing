"""Celery-задачи: yt-dlp → whisper → LLM → TTS → audio → БД + Redis Pub/Sub."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from celery import Task
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select

from app.core.config import settings
from app.core.logging import bind_task_context, clear_task_context, get_logger
from app.db.session import session_scope
from app.models.dubbing import DubbingStatus, DubbingTrack, TranscriptSegment
from app.models.video import Video, VideoStatus
from app.realtime.pubsub import pubsub_service
from app.services.audio import AudioError, audio_service
from app.services.llm import LLMError, llm_translator
from app.services.tts import TTSError, edge_tts_service
from app.services.whisper import WhisperError, whisper_service
from app.services.ytdlp import YtDlpError, ytdlp_service
from app.workers.celery_app import celery_app

log = get_logger(__name__)


def _video_dir(video_id: int, track_id: int) -> Path:
    """Рабочая папка дорожки: <storage>/media/<video_id>/<track_id>."""
    path = settings.media_root / str(video_id) / str(track_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _audio_url(track_id: int, filename: str) -> str:
    """Публичный URL аудио через API."""
    return f"{settings.api_v1_prefix}/dubbing/{track_id}/audio/{filename}"


async def _load_track_context(video_id: int, track_id: int) -> tuple[str, str, str]:
    """Возвращает URL ролика, пресет голоса и заголовок."""
    async with session_scope() as session:
        video = await session.get(Video, video_id)
        track = await session.get(DubbingTrack, track_id)
        if video is None or track is None:
            raise RuntimeError("Видео или дорожка не найдены")
        return video.original_url, track.voice_preset, video.title or ""


async def _set_video_status(
    video_id: int, status: str, error: str | None = None
) -> None:
    """Обновляет статус видео и текст ошибки."""
    async with session_scope() as session:
        video = await session.get(Video, video_id)
        if video is None:
            return
        video.status = status
        video.error_message = error
        await session.flush()


async def _set_track_status(
    track_id: int,
    status: str,
    *,
    full_audio_path: str | None = None,
    error: str | None = None,
) -> None:
    """Обновляет статус дорожки, путь к итоговому аудио и ошибку."""
    async with session_scope() as session:
        track = await session.get(DubbingTrack, track_id)
        if track is None:
            return
        track.status = status
        if full_audio_path is not None:
            track.full_audio_path = full_audio_path
        track.error_message = error
        await session.flush()


async def _persist_transcript(
    track_id: int, segments: list[dict[str, Any]]
) -> None:
    """Сохраняет оригинал и перевод всех сегментов одной транзакцией."""
    async with session_scope() as session:
        for seg in segments:
            session.add(
                TranscriptSegment(
                    dubbing_track_id=track_id,
                    segment_index=int(seg["segment_index"]),
                    start_time=float(seg["start"]),
                    end_time=float(seg["end"]),
                    original_text=str(seg["original_text"]),
                    translated_text=str(seg["translated_text"]),
                    is_ready=False,
                )
            )
        await session.flush()


async def _mark_segment_ready(
    track_id: int, segment_index: int, audio_chunk_path: str
) -> None:
    """Помечает сегмент готовым и сохраняет путь к его чанку."""
    async with session_scope() as session:
        result = await session.execute(
            select(TranscriptSegment).where(
                TranscriptSegment.dubbing_track_id == track_id,
                TranscriptSegment.segment_index == segment_index,
            )
        )
        segment = result.scalar_one_or_none()
        if segment is None:
            return
        segment.audio_chunk_path = audio_chunk_path
        segment.is_ready = True
        await session.flush()


async def _run_pipeline(video_id: int, track_id: int) -> dict[str, Any]:
    """Основной пайплайн обработки одного ролика."""
    bind_task_context(video_id=video_id, track_id=track_id)
    work_dir = _video_dir(video_id, track_id)

    original_url, voice_preset, title = await _load_track_context(video_id, track_id)
    await _set_video_status(video_id, VideoStatus.PROCESSING.value)
    await pubsub_service.publish_progress(
        track_id, video_id, stage="starting", percent=0.0, message=title
    )

    # 1. Метаданные + аудио
    meta = await ytdlp_service.fetch_metadata(original_url)
    audio = await ytdlp_service.download_audio(original_url, work_dir)
    playable_duration = float(meta.duration or audio.duration or 0.0)
    await pubsub_service.publish_progress(
        track_id, video_id, stage="downloaded", percent=8.0
    )

    # 2. Распознавание речи
    transcription = await whisper_service.transcribe(audio.path)
    await pubsub_service.publish_progress(
        track_id, video_id, stage="transcribed", percent=35.0
    )

    # 3. Перевод с адаптацией под тайминг
    translation = await llm_translator.translate_segments(
        list(transcription.segments), source_language=transcription.language
    )
    await pubsub_service.publish_progress(
        track_id, video_id, stage="translated", percent=50.0
    )

    # 4. Сохранение транскрипта
    await _persist_transcript(
        track_id,
        [
            {
                "segment_index": seg.index,
                "start": seg.start,
                "end": seg.end,
                "original_text": seg.original_text,
                "translated_text": seg.translated_text,
            }
            for seg in translation.segments
        ],
    )

    # 5. Синтез + подгонка по окнам
    chunk_dir = work_dir / "chunks"
    fitted_dir = chunk_dir / "fitted"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    fitted_dir.mkdir(parents=True, exist_ok=True)

    tts_results = await edge_tts_service.synthesize_batch(
        [(seg.index, seg.translated_text) for seg in translation.segments],
        voice_preset=voice_preset,
        output_dir=chunk_dir,
    )
    tts_by_index = {res.segment_index: res for res in tts_results}

    timed_chunks: list[tuple[float, float, Path]] = []
    total = len(translation.segments)

    for position, seg in enumerate(translation.segments, start=1):
        tts = tts_by_index.get(seg.index)
        if tts is None:
            log.warning("pipeline.segment.tts_missing", segment=seg.index)
            continue

        window = max(0.05, seg.end - seg.start)
        fitted = await audio_service.fit_to_window(
            tts.audio_path,
            fitted_dir / f"fit_{seg.index:05d}.mp3",
            window,
        )

        await _mark_segment_ready(track_id, seg.index, str(fitted.path))
        await pubsub_service.publish_segment_ready(
            track_id=track_id,
            video_id=video_id,
            segment_index=seg.index,
            start=seg.start,
            end=seg.end,
            audio_url=_audio_url(track_id, f"segment_{seg.index:05d}.mp3"),
            original_text=seg.original_text,
            translated_text=seg.translated_text,
        )
        timed_chunks.append((seg.start, seg.end, fitted.path))

        percent = 50.0 + (position / max(1, total)) * 40.0
        await pubsub_service.publish_progress(
            track_id, video_id, stage="synthesizing", percent=percent
        )

    # 6. Финальная нормализованная дорожка
    if not timed_chunks:
        raise RuntimeError("Ни один сегмент не озвучен")

    last_end = max(end for _, end, _ in timed_chunks)
    final_mp3 = work_dir / "full_audio.mp3"
    final_loud = work_dir / "full_audio_loud.mp3"

    await audio_service.build_timed_track(
        timed_chunks, final_mp3, max(playable_duration, last_end + 0.5)
    )
    await audio_service.normalize_loudness(final_mp3, final_loud)

    await _set_track_status(
        track_id,
        DubbingStatus.COMPLETED.value,
        full_audio_path=str(final_loud),
    )
    await _set_video_status(video_id, VideoStatus.COMPLETED.value)
    await pubsub_service.publish_completed(
        track_id, video_id, _audio_url(track_id, "full_audio_loud.mp3")
    )
    await pubsub_service.publish_progress(
        track_id, video_id, stage="completed", percent=100.0
    )

    return {
        "video_id": video_id,
        "track_id": track_id,
        "segments": len(timed_chunks),
        "audio_path": str(final_loud),
    }


async def _fail_pipeline(video_id: int, track_id: int, message: str) -> None:
    """Помечает видео и дорожку как failed и отправляет событие в Pub/Sub."""
    await _set_video_status(video_id, VideoStatus.FAILED.value, message)
    await _set_track_status(track_id, DubbingStatus.FAILED.value, error=message)
    await pubsub_service.publish_failed(track_id, video_id, message)


@celery_app.task(
    name="app.workers.tasks.process_video",
    bind=True,
    max_retries=2,
    acks_late=True,
)
def process_video(self: Task, video_id: int, track_id: int) -> dict[str, Any]:
    """Точка входа полного пайплайна обработки ролика."""
    log.info("task.process_video.start", video_id=video_id, track_id=track_id)
    try:
        result = asyncio.run(_run_pipeline(video_id, track_id))
        log.info("task.process_video.done", **result)
        return result
    except SoftTimeLimitExceeded:
        log.warning("task.process_video.soft_timeout", video_id=video_id)
        asyncio.run(
            _fail_pipeline(video_id, track_id, "Обработка прервана по таймауту")
        )
        raise
    except (
        YtDlpError,
        WhisperError,
        LLMError,
        TTSError,
        AudioError,
        RuntimeError,
    ) as exc:
        message = str(exc)
        log.exception("task.process_video.failed", video_id=video_id, error=message)
        asyncio.run(_fail_pipeline(video_id, track_id, message))
        raise
    finally:
        clear_task_context()


@celery_app.task(
    name="app.workers.tasks.process_segment",
    bind=True,
    max_retries=3,
    acks_late=True,
)
def process_segment(
    self: Task,
    track_id: int,
    video_id: int,
    segment_index: int,
    translated_text: str,
    start: float,
    end: float,
    voice_preset: str,
) -> dict[str, Any]:
    """Повторный синтез отдельного сегмента."""

    async def _run() -> dict[str, Any]:
        work_dir = _video_dir(video_id, track_id)
        chunk_dir = work_dir / "chunks"
        fitted_dir = chunk_dir / "fitted"
        chunk_dir.mkdir(parents=True, exist_ok=True)
        fitted_dir.mkdir(parents=True, exist_ok=True)

        result = await edge_tts_service.synthesize(
            segment_index=segment_index,
            text=translated_text,
            voice_preset=voice_preset,
            output_dir=chunk_dir,
        )
        fitted = await audio_service.fit_to_window(
            result.audio_path,
            fitted_dir / f"fit_{segment_index:05d}.mp3",
            max(0.05, end - start),
        )
        await _mark_segment_ready(track_id, segment_index, str(fitted.path))
        await pubsub_service.publish_segment_ready(
            track_id=track_id,
            video_id=video_id,
            segment_index=segment_index,
            start=start,
            end=end,
            audio_url=_audio_url(track_id, f"segment_{segment_index:05d}.mp3"),
            original_text="",
            translated_text=translated_text,
        )
        return {
            "track_id": track_id,
            "segment_index": segment_index,
            "audio_path": str(fitted.path),
        }

    bind_task_context(video_id=video_id, track_id=track_id, segment=segment_index)
    try:
        return asyncio.run(_run())
    except (TTSError, AudioError) as exc:
        log.exception("task.process_segment.failed", segment=segment_index)
        raise self.retry(exc=exc, countdown=5) from exc
    finally:
        clear_task_context()


__all__ = ["process_video", "process_segment"]

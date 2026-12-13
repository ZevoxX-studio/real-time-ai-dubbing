"""Транскрибация через faster-whisper с VAD и точными таймкодами."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)


class WhisperError(RuntimeError):
    """Ошибка транскрибации."""


@dataclass(frozen=True, slots=True)
class TranscriptSegmentData:
    """Один распознанный сегмент с таймкодами."""

    index: int
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True, slots=True)
class TranscriptionResult:
    """Результат транскрибации файла целиком."""

    language: str
    language_probability: float
    duration: float
    segments: tuple[TranscriptSegmentData, ...]


class WhisperService:
    """Ленивая загрузка и инференс faster-whisper."""

    def __init__(self) -> None:
        self._model: Any | None = None
        self._lock = asyncio.Lock()

    def _load_model_sync(self) -> Any:
        """Синхронная загрузка модели (вызывается внутри to_thread)."""
        from faster_whisper import WhisperModel

        log.info(
            "whisper.load",
            model=settings.whisper_model_size,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute_type,
        )
        kwargs: dict[str, Any] = {
            "device": settings.whisper_device,
            "compute_type": settings.whisper_compute_type,
        }
        if settings.whisper_cpu_threads > 0:
            kwargs["cpu_threads"] = settings.whisper_cpu_threads
        return WhisperModel(settings.whisper_model_size, **kwargs)

    async def _get_model(self) -> Any:
        """Возвращает модель, загружая её при первом вызове."""
        if self._model is not None:
            return self._model
        async with self._lock:
            if self._model is None:
                self._model = await asyncio.to_thread(self._load_model_sync)
        return self._model

    def _transcribe_sync(
        self, model: Any, audio_path: str
    ) -> tuple[str, float, float, list[TranscriptSegmentData]]:
        """Синхронный инференс: язык, вероятность, длительность, сегменты."""
        segments_iter, info = model.transcribe(
            audio_path,
            beam_size=settings.whisper_beam_size,
            vad_filter=settings.whisper_vad_filter,
            vad_parameters={
                "min_silence_duration_ms": settings.whisper_vad_min_silence_ms,
            },
            language=settings.whisper_language,
            word_timestamps=False,
            condition_on_previous_text=False,
        )

        collected: list[TranscriptSegmentData] = []
        max_end = 0.0
        idx = 0

        for seg in segments_iter:
            text = (seg.text or "").strip()
            if not text:
                continue

            start = float(seg.start)
            end = float(seg.end)
            if end <= start:
                continue

            if (
                collected
                and start - collected[-1].end <= settings.segment_merge_gap
                and collected[-1].duration < settings.segment_min_duration
            ):
                prev = collected[-1]
                collected[-1] = TranscriptSegmentData(
                    index=prev.index,
                    start=prev.start,
                    end=end,
                    text=f"{prev.text} {text}".strip(),
                )
                max_end = max(max_end, end)
                continue

            if end - start > settings.segment_max_duration:
                end = start + settings.segment_max_duration

            collected.append(
                TranscriptSegmentData(index=idx, start=start, end=end, text=text)
            )
            idx += 1
            max_end = max(max_end, end)

        return (
            str(getattr(info, "language", settings.whisper_language or "en")),
            float(getattr(info, "language_probability", 0.0)),
            max_end,
            collected,
        )

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        """Транскрибирует аудиофайл в список сегментов с таймкодами."""
        if not audio_path.exists():
            raise WhisperError(f"Аудиофайл не найден: {audio_path}")

        model = await self._get_model()
        try:
            language, prob, duration, segments = await asyncio.to_thread(
                self._transcribe_sync, model, str(audio_path)
            )
        except Exception as exc:
            log.exception("whisper.transcribe.failed", path=str(audio_path))
            raise WhisperError(f"Транскрибация не удалась: {exc}") from exc

        if not segments:
            raise WhisperError("Речь не обнаружена (VAD вернул пустой результат)")

        log.info(
            "whisper.transcribe.ok",
            path=str(audio_path),
            language=language,
            segments=len(segments),
            duration=duration,
        )
        return TranscriptionResult(
            language=language,
            language_probability=prob,
            duration=duration,
            segments=tuple(segments),
        )

    def unload(self) -> None:
        """Освобождает модель (для воркеров с ограничением памяти)."""
        self._model = None
        log.info("whisper.unloaded")


whisper_service = WhisperService()

"""Pydantic-схемы запросов и ответов API."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

VoicePresetLiteral = Literal["male", "female"]


class DubbingCreateRequest(BaseModel):
    """Запрос на создание перевода ролика."""

    model_config = ConfigDict(str_strip_whitespace=True)

    url: Annotated[str, Field(min_length=8, max_length=2048)]
    voice_preset: VoicePresetLiteral = "female"
    target_language: Annotated[str, Field(min_length=2, max_length=8)] = "ru"

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        """Проверяет, что ссылка валидна и http(s)."""
        try:
            parsed = HttpUrl(value)
        except ValueError as exc:
            raise ValueError("Некорректная ссылка на видео") from exc
        if parsed.scheme not in ("http", "https"):
            raise ValueError("Поддерживаются только http и https")
        return str(parsed)


class SegmentOut(BaseModel):
    """Один сегмент с переводом и ссылкой на чанк."""

    model_config = ConfigDict(from_attributes=True)

    segment_index: int
    start_time: float
    end_time: float
    original_text: str
    translated_text: str | None = None
    is_ready: bool
    audio_url: str | None = None


class DubbingTrackOut(BaseModel):
    """Информация о дорожке перевода."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    video_id: int
    target_language: str
    voice_preset: str
    status: Literal["processing", "completed", "failed"]
    full_audio_url: str | None = None
    error_message: str | None = None
    created_at: datetime
    segments: list[SegmentOut] = Field(default_factory=list)


class VideoOut(BaseModel):
    """Информация о видео."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    platform: str
    external_video_id: str
    original_url: str
    title: str | None
    duration: float | None
    thumbnail_url: str | None
    status: Literal["queued", "processing", "completed", "failed"]
    error_message: str | None = None
    created_at: datetime


class DubbingCreateResponse(BaseModel):
    """Ответ на создание перевода: видео + дорожка + ссылки на стримы."""

    video: VideoOut
    track: DubbingTrackOut
    events_url: str
    stream_url: str
    cached: bool = False


class DubbingStatusResponse(BaseModel):
    """Краткий статус дорожки для опроса."""

    video_id: int
    track_id: int
    video_status: str
    track_status: str
    segments_total: int
    segments_ready: int
    progress_percent: float
    full_audio_url: str | None = None


class TrackListResponse(BaseModel):
    """Список дорожек пользователя (свежие сверху)."""

    items: list[DubbingTrackOut]
    total: int


class ErrorResponse(BaseModel):
    """Унифицированный ответ с ошибкой."""

    detail: str
    code: str | None = None

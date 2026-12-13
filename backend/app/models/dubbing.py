"""Модели `dubbing_tracks` и `transcript_segments`."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.mixins import TimestampMixin

if TYPE_CHECKING:
    from app.models.video import Video


class DubbingStatus(StrEnum):
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class VoicePreset(StrEnum):
    MALE = "male"
    FEMALE = "female"


class DubbingTrack(Base, TimestampMixin):
    """Одна дорожка перевода: язык + пресет голоса."""

    __tablename__ = "dubbing_tracks"
    __table_args__ = (
        UniqueConstraint(
            "video_id",
            "target_language",
            "voice_preset",
            name="uq_dubbing_tracks_video_lang_voice",
        ),
        Index("ix_dubbing_tracks_video_status", "video_id", "status"),
        {"comment": "Дорожки перевода: язык и голос"},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    video_id: Mapped[int] = mapped_column(
        ForeignKey("videos.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_language: Mapped[str] = mapped_column(
        String(8), nullable=False, default="ru", server_default="ru"
    )
    voice_preset: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=VoicePreset.FEMALE.value,
        server_default=VoicePreset.FEMALE.value,
    )

    full_audio_path: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=DubbingStatus.PROCESSING.value,
        server_default=DubbingStatus.PROCESSING.value,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)

    video: Mapped["Video"] = relationship(back_populates="dubbing_tracks", lazy="joined")
    segments: Mapped[list["TranscriptSegment"]] = relationship(
        back_populates="dubbing_track",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="TranscriptSegment.segment_index",
        lazy="selectin",
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<DubbingTrack id={self.id} video_id={self.video_id} "
            f"lang={self.target_language!r} voice={self.voice_preset!r} "
            f"status={self.status!r}>"
        )


class TranscriptSegment(Base, TimestampMixin):
    """Сегмент речи: таймкод, оригинал, перевод, аудиочанк."""

    __tablename__ = "transcript_segments"
    __table_args__ = (
        UniqueConstraint(
            "dubbing_track_id",
            "segment_index",
            name="uq_transcript_segments_track_index",
        ),
        Index("ix_transcript_segments_track_start", "dubbing_track_id", "start_time"),
        Index("ix_transcript_segments_ready", "dubbing_track_id", "is_ready"),
        {"comment": "Сегменты речи с таймкодами и переводами"},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    dubbing_track_id: Mapped[int] = mapped_column(
        ForeignKey("dubbing_tracks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    segment_index: Mapped[int] = mapped_column(nullable=False)

    start_time: Mapped[float] = mapped_column(Float, nullable=False)
    end_time: Mapped[float] = mapped_column(Float, nullable=False)

    original_text: Mapped[str] = mapped_column(Text, nullable=False)
    translated_text: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    audio_chunk_path: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    is_ready: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    dubbing_track: Mapped["DubbingTrack"] = relationship(
        back_populates="segments", lazy="joined"
    )

    @property
    def duration(self) -> float:
        return self.end_time - self.start_time

    @property
    def is_translated(self) -> bool:
        return bool(self.translated_text and self.translated_text.strip())

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<TranscriptSegment track={self.dubbing_track_id} idx={self.segment_index} "
            f"{self.start_time:.2f}-{self.end_time:.2f}s ready={self.is_ready}>"
        )

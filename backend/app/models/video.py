"""Модель `videos` — исходный ролик на озвучку."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Float, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.mixins import TimestampMixin

if TYPE_CHECKING:
    from app.models.dubbing import DubbingTrack


class VideoStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class Platform(StrEnum):
    YOUTUBE = "youtube"
    VIMEO = "vimeo"
    RUTUBE = "rutube"
    DAILYMOTION = "dailymotion"
    VK = "vk"
    OTHER = "other"


class Video(Base, TimestampMixin):
    """Оригинальный ролик, для которого запрошена озвучка."""

    __tablename__ = "videos"
    __table_args__ = (
        Index(
            "uq_videos_platform_external_id",
            "platform",
            "external_video_id",
            unique=True,
        ),
        Index("ix_videos_status_created_at", "status", "created_at"),
        {"comment": "Исходные видео, поставленные в очередь на озвучку"},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    external_video_id: Mapped[str] = mapped_column(String(128), nullable=False)
    original_url: Mapped[str] = mapped_column(Text, nullable=False)

    title: Mapped[str | None] = mapped_column(String(512), nullable=True, default=None)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    thumbnail_url: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)

    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=VideoStatus.QUEUED.value,
        server_default=VideoStatus.QUEUED.value,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)

    dubbing_tracks: Mapped[list["DubbingTrack"]] = relationship(
        back_populates="video",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="DubbingTrack.id",
        lazy="selectin",
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<Video id={self.id} platform={self.platform!r} "
            f"external_id={self.external_video_id!r} status={self.status!r}>"
        )

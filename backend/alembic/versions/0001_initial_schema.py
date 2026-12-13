"""initial schema: videos, dubbing_tracks, transcript_segments

Revision ID: 0001
Revises:
Create Date: 2026-12-13 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "videos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("external_video_id", sa.String(length=128), nullable=False),
        sa.Column("original_url", sa.Text(), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("duration", sa.Float(), nullable=True),
        sa.Column("thumbnail_url", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_videos")),
        comment="Исходные видео, поставленные в очередь на озвучку",
    )
    op.create_index(op.f("ix_videos_platform"), "videos", ["platform"], unique=False)
    op.create_index(
        "uq_videos_platform_external_id",
        "videos",
        ["platform", "external_video_id"],
        unique=True,
    )
    op.create_index(
        "ix_videos_status_created_at", "videos", ["status", "created_at"], unique=False
    )

    op.create_table(
        "dubbing_tracks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("video_id", sa.Integer(), nullable=False),
        sa.Column("target_language", sa.String(length=8), server_default="ru", nullable=False),
        sa.Column("voice_preset", sa.String(length=16), server_default="female", nullable=False),
        sa.Column("full_audio_path", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="processing", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["video_id"],
            ["videos.id"],
            name=op.f("fk_dubbing_tracks_video_id_videos"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dubbing_tracks")),
        sa.UniqueConstraint(
            "video_id",
            "target_language",
            "voice_preset",
            name="uq_dubbing_tracks_video_lang_voice",
        ),
        comment="Дорожки перевода: язык и голос",
    )
    op.create_index(op.f("ix_dubbing_tracks_video_id"), "dubbing_tracks", ["video_id"])
    op.create_index(
        "ix_dubbing_tracks_video_status", "dubbing_tracks", ["video_id", "status"]
    )

    op.create_table(
        "transcript_segments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("dubbing_track_id", sa.Integer(), nullable=False),
        sa.Column("segment_index", sa.Integer(), nullable=False),
        sa.Column("start_time", sa.Float(), nullable=False),
        sa.Column("end_time", sa.Float(), nullable=False),
        sa.Column("original_text", sa.Text(), nullable=False),
        sa.Column("translated_text", sa.Text(), nullable=True),
        sa.Column("audio_chunk_path", sa.Text(), nullable=True),
        sa.Column("is_ready", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["dubbing_track_id"],
            ["dubbing_tracks.id"],
            name=op.f("fk_transcript_segments_dubbing_track_id_dubbing_tracks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transcript_segments")),
        sa.UniqueConstraint(
            "dubbing_track_id", "segment_index", name="uq_transcript_segments_track_index"
        ),
        comment="Сегменты речи с таймкодами и переводами",
    )
    op.create_index(
        op.f("ix_transcript_segments_dubbing_track_id"),
        "transcript_segments",
        ["dubbing_track_id"],
    )
    op.create_index(
        "ix_transcript_segments_track_start",
        "transcript_segments",
        ["dubbing_track_id", "start_time"],
    )
    op.create_index(
        "ix_transcript_segments_ready", "transcript_segments", ["dubbing_track_id", "is_ready"]
    )


def downgrade() -> None:
    op.drop_index("ix_transcript_segments_ready", table_name="transcript_segments")
    op.drop_index("ix_transcript_segments_track_start", table_name="transcript_segments")
    op.drop_index(
        op.f("ix_transcript_segments_dubbing_track_id"), table_name="transcript_segments"
    )
    op.drop_table("transcript_segments")

    op.drop_index("ix_dubbing_tracks_video_status", table_name="dubbing_tracks")
    op.drop_index(op.f("ix_dubbing_tracks_video_id"), table_name="dubbing_tracks")
    op.drop_table("dubbing_tracks")

    op.drop_index("ix_videos_status_created_at", table_name="videos")
    op.drop_index("uq_videos_platform_external_id", table_name="videos")
    op.drop_index(op.f("ix_videos_platform"), table_name="videos")
    op.drop_table("videos")

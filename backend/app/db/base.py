"""DeclarativeBase и метаданные для Alembic."""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Базовый класс ORM-моделей."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    def to_dict(self) -> dict[str, object]:
        return {c.key: getattr(self, c.key) for c in self.__table__.columns}


# Импорт в конце: модели регистрируются в Base.metadata.
from app.models.dubbing import DubbingTrack, TranscriptSegment  # noqa: E402,F401
from app.models.video import Video  # noqa: E402,F401

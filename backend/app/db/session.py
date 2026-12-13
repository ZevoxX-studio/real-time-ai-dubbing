"""Асинхронный движок SQLAlchemy 2.0 и фабрики сессий."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

engine: AsyncEngine = create_async_engine(
    settings.database_url,
    echo=settings.postgres_echo,
    pool_size=settings.postgres_pool_size,
    max_overflow=settings.postgres_max_overflow,
    pool_timeout=settings.postgres_pool_timeout,
    pool_pre_ping=True,
    pool_recycle=settings.postgres_pool_recycle,
    future=True,
    connect_args={
        "server_settings": {
            "application_name": "ai-dubbing-backend",
            "jit": "off",
        },
    },
)

async_session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI-зависимость: сессия на запрос с коммитом/откатом."""
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            log.exception("db.session.rollback")
            raise


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Сессия для Celery-задач и сервисов."""
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def check_database() -> bool:
    """Проверка живости БД для health-эндпоинта."""
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return True
    except Exception:
        log.exception("db.healthcheck.failed")
        return False


async def dispose_engine() -> None:
    """Закрывает пул при остановке приложения."""
    await engine.dispose()
    log.info("db.engine.disposed")

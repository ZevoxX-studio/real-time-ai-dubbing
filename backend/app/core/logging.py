"""Структурированное логирование через structlog."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from app.core.config import settings

_CONFIGURED: bool = False


def configure_logging() -> None:
    """Настраивает structlog и корневой logger; повторный вызов безопасен."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    log_level = getattr(logging, settings.log_level, logging.INFO)

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=log_level,
        force=True,
    )

    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
    ]

    renderer: Any
    if settings.log_json or settings.is_production:
        renderer = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty())

    structlog.configure(
        processors=[*shared, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )

    for noisy in (
        "uvicorn.access",
        "httpx",
        "httpcore",
        "faster_whisper",
        "multipart",
        "asyncio",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _CONFIGURED = True


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Возвращает связанный logger с именем модуля."""
    if not _CONFIGURED:
        configure_logging()
    return structlog.get_logger(name)


def bind_task_context(**kwargs: Any) -> None:
    """Привязка контекста задачи к логам (video_id, track_id, task_id)."""
    structlog.contextvars.bind_contextvars(**kwargs)


def clear_task_context() -> None:
    """Очистка контекста (в finally обработчика)."""
    structlog.contextvars.clear_contextvars()

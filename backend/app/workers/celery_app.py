"""Конфигурация Celery для пайплайна озвучки."""

from __future__ import annotations

from celery import Celery

from app.core.config import settings

celery_app = Celery(
    "ai_dubbing",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.workers.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=settings.celery_task_time_limit,
    task_soft_time_limit=settings.celery_task_soft_time_limit,
    task_default_queue="default",
    task_routes={
        "app.workers.tasks.process_video": {"queue": "dubbing"},
        "app.workers.tasks.process_segment": {"queue": "dubbing"},
    },
    task_annotations={
        "app.workers.tasks.process_video": {"max_retries": 2},
        "app.workers.tasks.process_segment": {"max_retries": 3},
    },
    result_expires=3600,
    broker_connection_retry_on_startup=True,
)

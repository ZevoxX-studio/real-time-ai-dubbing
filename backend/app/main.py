"""Точка входа FastAPI: CORS, lifespan, healthcheck, подключение роутеров."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import ORJSONResponse

from app import __version__
from app.api.v1.router import api_router
from app.core.config import settings
from app.core.logging import configure_logging, get_logger
from app.db.session import check_database, dispose_engine
from app.realtime.pubsub import pubsub_service
from app.services.llm import llm_translator

configure_logging()
log = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Открывает и корректно закрывает все внешние соединения."""
    log.info("app.startup", env=settings.app_env, version=__version__)
    try:
        yield
    finally:
        log.info("app.shutdown.begin")
        await llm_translator.close()
        await pubsub_service.close()
        await dispose_engine()
        log.info("app.shutdown.done")


app = FastAPI(
    title=settings.app_name,
    version=__version__,
    default_response_class=ORJSONResponse,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=settings.cors_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "Content-Range",
        "Accept-Ranges",
        "Content-Length",
        "Content-Disposition",
    ],
)

app.include_router(api_router, prefix=settings.api_v1_prefix)


@app.get("/", tags=["meta"])
async def root() -> dict[str, str]:
    """Корневой эндпоинт со ссылками на документацию и API."""
    return {
        "name": settings.app_name,
        "version": __version__,
        "docs": "/docs",
        "api": settings.api_v1_prefix,
    }


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    """Проверка живости приложения и базы данных."""
    db_ok = await check_database()
    return {
        "status": "ok" if db_ok else "degraded",
        "database": "up" if db_ok else "down",
        "version": __version__,
        "env": settings.app_env,
    }


@app.get("/health/live", tags=["health"])
async def liveness() -> dict[str, str]:
    """Liveness-проба для оркестратора."""
    return {"status": "alive"}

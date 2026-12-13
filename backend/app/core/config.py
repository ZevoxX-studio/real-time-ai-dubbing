"""Централизованная конфигурация приложения (Pydantic Settings v2).

Все значения переопределяются переменными окружения и/или `.env`.
Критичные для аудио-пайплайна параметры — cookies и proxy для yt-dlp,
лимит atempo, concurrency TTS, размер VAD-окна — вынесены в настройки,
чтобы их можно было менять без правок кода и без пересборки образа.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
AppEnv = Literal["development", "staging", "production", "test"]
WhisperSize = Literal["tiny", "base", "small", "medium", "large-v2", "large-v3"]
WhisperDevice = Literal["cpu", "cuda", "auto"]
WhisperCompute = Literal["int8", "int8_float16", "float16", "float32", "auto"]


class Settings(BaseSettings):
    """Единый объект настроек, читаемый из окружения и `.env`."""

    model_config = SettingsConfigDict(
        env_file=(BASE_DIR / ".env", Path(".env")),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        validate_default=True,
    )

    # ── Application ──────────────────────────────────────────────────
    app_env: AppEnv = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_name: str = "Real-Time AI Dubbing Platform"
    app_version: str = "0.1.0"
    api_v1_prefix: str = "/api/v1"
    log_level: LogLevel = "INFO"
    log_json: bool = False
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:3000",
        ]
    )
    cors_allow_credentials: bool = True
    trusted_hosts: list[str] = Field(default_factory=lambda: ["*"])

    # ── PostgreSQL ───────────────────────────────────────────────────
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "dubbing"
    postgres_password: str = "dubbing"
    postgres_db: str = "dubbing"
    postgres_pool_size: int = 10
    postgres_max_overflow: int = 20
    postgres_pool_timeout: int = 30
    postgres_pool_recycle: int = 1800
    postgres_echo: bool = False

    # ── Redis / Celery ───────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"
    celery_task_time_limit: int = 3600
    celery_task_soft_time_limit: int = 3300
    celery_worker_concurrency: int = 2

    # ── Storage ──────────────────────────────────────────────────────
    storage_dir: Path = BASE_DIR / "storage"

    # ── YouTube anti-bot / yt-dlp ────────────────────────────────────
    yt_cookies_file: str | None = None
    yt_proxy_url: str | None = None
    yt_socket_timeout: int = 30
    yt_retries: int = 3
    yt_fragment_concurrency: int = 4
    yt_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

    # ── LLM (OpenAI-compatible) ──────────────────────────────────────
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_timeout: float = 60.0
    openai_max_retries: int = 3
    openai_temperature: float = 0.3
    llm_batch_size: int = 12
    llm_max_chars_per_segment: int = 400

    # ── Whisper ──────────────────────────────────────────────────────
    whisper_model_size: WhisperSize = "small"
    whisper_device: WhisperDevice = "cpu"
    whisper_compute_type: WhisperCompute = "int8"
    whisper_beam_size: int = 5
    whisper_vad_filter: bool = True
    whisper_vad_min_silence_ms: int = 500
    whisper_language: str | None = None
    whisper_cpu_threads: int = 0

    # ── TTS ──────────────────────────────────────────────────────────
    tts_max_concurrency: int = 3
    tts_voice_male: str = "ru-RU-DmitryNeural"
    tts_voice_female: str = "ru-RU-SvetlanaNeural"
    tts_rate_percent: int = 0
    tts_volume_percent: int = 0
    tts_pitch_hz: int = 0
    tts_retry_attempts: int = 3
    tts_retry_base_delay: float = 1.5
    tts_retry_max_delay: float = 20.0
    tts_sample_rate: int = 24000

    # ── Тайминги / аудио ─────────────────────────────────────────────
    atempo_max_rate: float = 1.30
    atempo_min_rate: float = 1.00
    loudnorm_i: float = -16.0
    loudnorm_tp: float = -1.5
    loudnorm_lra: float = 11.0
    duck_lead_ms: int = 150
    duck_fade_ms: int = 120
    duck_level_percent: int = 15
    segment_pad_after_ms: int = 40
    segment_min_duration: float = 0.25
    segment_max_duration: float = 30.0
    segment_merge_gap: float = 0.20

    # ── Стриминг видео ───────────────────────────────────────────────
    stream_chunk_size: int = 1024 * 512
    stream_cache_ttl: int = 3600

    # ── Валидаторы ───────────────────────────────────────────────────
    @field_validator("cors_origins", "trusted_hosts", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("yt_cookies_file", "yt_proxy_url", "whisper_language", mode="before")
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("yt_cookies_file", mode="after")
    @classmethod
    def _check_cookies_file(cls, value: str | None) -> str | None:
        if value is None:
            return None
        path = Path(value).expanduser()
        if not path.exists():
            raise ValueError(f"YT_COOKIES_FILE указывает на несуществующий файл: {path}")
        return str(path)

    @field_validator("atempo_max_rate", mode="after")
    @classmethod
    def _check_atempo(cls, value: float) -> float:
        if not 1.0 <= value <= 2.0:
            raise ValueError("ATEMPO_MAX_RATE должен быть в диапазоне 1.0 … 2.0")
        return value

    @field_validator("tts_max_concurrency", mode="after")
    @classmethod
    def _check_tts_concurrency(cls, value: int) -> int:
        if not 1 <= value <= 10:
            raise ValueError("TTS_MAX_CONCURRENCY должен быть в диапазоне 1 … 10")
        return value

    @field_validator("storage_dir", mode="after")
    @classmethod
    def _ensure_storage(cls, value: Path) -> Path:
        value.mkdir(parents=True, exist_ok=True)
        return value

    # ── Производные значения ─────────────────────────────────────────
    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_url(self) -> str:
        """DSN для asyncpg."""
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sync_database_url(self) -> str:
        """DSN для синхронных утилит (psql, отладка)."""
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def media_root(self) -> Path:
        path = self.storage_dir / "media"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @computed_field  # type: ignore[prop-decorator]
    @property
    def audio_root(self) -> Path:
        path = self.storage_dir / "audio"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @computed_field  # type: ignore[prop-decorator]
    @property
    def temp_root(self) -> Path:
        path = self.storage_dir / "tmp"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_testing(self) -> bool:
        return self.app_env == "test"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ytdlp_common_opts(self) -> dict[str, object]:
        """Общие опции yt-dlp: cookies, proxy, UA, таймауты, повторы."""
        opts: dict[str, object] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": self.yt_socket_timeout,
            "retries": self.yt_retries,
            "fragment_retries": self.yt_retries,
            "concurrent_fragment_downloads": self.yt_fragment_concurrency,
            "http_headers": {"User-Agent": self.yt_user_agent},
        }
        if self.yt_cookies_file:
            opts["cookiefile"] = self.yt_cookies_file
        if self.yt_proxy_url:
            opts["proxy"] = self.yt_proxy_url
        return opts

    def voice_for_preset(self, preset: str) -> str:
        """Голос edge-tts для пресета `male` / `female`."""
        if preset == "male":
            return self.tts_voice_male
        if preset == "female":
            return self.tts_voice_female
        raise ValueError(f"Неизвестный пресет голоса: {preset!r}")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Кэшированный экземпляр настроек (одна копия на процесс)."""
    return Settings()


settings: Settings = get_settings()

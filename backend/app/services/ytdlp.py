"""Сервис yt-dlp: метаданные, скачивание аудио/видео и прямая ссылка на поток.

Все вызовы идут через `settings.ytdlp_common_opts`, поэтому cookies
(`YT_COOKIES_FILE`) и прокси (`YT_PROXY_URL`) подключаются автоматически.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.core.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

_YOUTUBE_HOSTS = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"}
)
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")


class YtDlpError(RuntimeError):
    """Ошибка извлечения или скачивания медиа."""


@dataclass(frozen=True, slots=True)
class VideoMetadata:
    """Нормализованные метаданные ролика."""

    platform: str
    external_video_id: str
    original_url: str
    title: str | None
    duration: float | None
    thumbnail_url: str | None
    webpage_url: str
    is_live: bool


@dataclass(frozen=True, slots=True)
class AudioDownload:
    """Результат скачивания аудиодорожки."""

    path: Path
    duration: float
    format_name: str


def detect_platform(url: str) -> str:
    """Определяет платформу по хосту ссылки."""
    host = (urlparse(url).hostname or "").lower()
    if host in _YOUTUBE_HOSTS:
        return "youtube"
    if "vimeo" in host:
        return "vimeo"
    if "rutube" in host:
        return "rutube"
    if "dailymotion" in host:
        return "dailymotion"
    if "vk.com" in host or "vkvideo" in host:
        return "vk"
    return "other"


def extract_external_id(url: str) -> str:
    """Извлекает ID ролика из ссылки (YouTube — `v`, `youtu.be/ID`, `shorts/ID`)."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()

    if host in _YOUTUBE_HOSTS:
        if host == "youtu.be":
            candidate = parsed.path.lstrip("/").split("/")[0]
        else:
            query_id = parse_qs(parsed.query).get("v", [None])[0]
            if query_id:
                candidate = query_id
            else:
                parts = [p for p in parsed.path.split("/") if p]
                candidate = parts[-1] if parts else ""
        if _VIDEO_ID_RE.match(candidate):
            return candidate

    digest = abs(hash(url))
    return f"u{digest:x}"


class YtDlpService:
    """Асинхронная обёртка над yt-dlp (вызовы в отдельном потоке)."""

    def __init__(self) -> None:
        self._base_opts: dict[str, Any] = dict(settings.ytdlp_common_opts)

    def _opts(self, **extra: Any) -> dict[str, Any]:
        opts = dict(self._base_opts)
        opts.update(extra)
        return opts

    @staticmethod
    def _run_blocking(opts: dict[str, Any], url: str) -> dict[str, Any]:
        """Синхронный вызов yt-dlp: возвращает info-dict без скачивания."""
        from yt_dlp import YoutubeDL

        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info is None:
                raise YtDlpError("yt-dlp вернул пустые метаданные")
            return dict(info)

    @staticmethod
    def _download_blocking(opts: dict[str, Any], url: str) -> dict[str, Any]:
        """Синхронное скачивание по заданным опциям."""
        from yt_dlp import YoutubeDL

        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info is None:
                raise YtDlpError("yt-dlp не вернул результат скачивания")
            return dict(info)

    async def fetch_metadata(self, url: str) -> VideoMetadata:
        """Возвращает метаданные ролика без скачивания."""
        opts = self._opts(skip_download=True, extract_flat=False)
        try:
            info = await asyncio.to_thread(self._run_blocking, opts, url)
        except Exception as exc:
            log.exception("ytdlp.metadata.failed", url=url)
            raise YtDlpError(f"Не удалось получить метаданные: {exc}") from exc

        platform = detect_platform(url)
        external_id = str(info.get("id") or extract_external_id(url))
        duration_raw = info.get("duration")
        duration = float(duration_raw) if duration_raw is not None else None

        meta = VideoMetadata(
            platform=platform,
            external_video_id=external_id,
            original_url=url,
            title=(info.get("title") or None),
            duration=duration,
            thumbnail_url=(info.get("thumbnail") or None),
            webpage_url=str(info.get("webpage_url") or url),
            is_live=bool(info.get("is_live")),
        )
        log.info(
            "ytdlp.metadata.ok",
            platform=meta.platform,
            video_id=meta.external_video_id,
            duration=meta.duration,
        )
        return meta

    async def download_audio(self, url: str, target_dir: Path) -> AudioDownload:
        """Скачивает только аудиодорожку (m4a/opus) в `target_dir`."""
        target_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(target_dir / "%(id)s.%(ext)s")
        opts = self._opts(
            format="bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best",
            outtmpl=outtmpl,
            skip_download=False,
            quiet=True,
        )
        try:
            info = await asyncio.to_thread(self._download_blocking, opts, url)
        except Exception as exc:
            log.exception("ytdlp.audio.failed", url=url)
            raise YtDlpError(f"Не удалось скачать аудио: {exc}") from exc

        raw_path = info.get("_filename") or info.get("requested_downloads", [{}])[0].get("filepath")
        if not raw_path:
            candidates = sorted(target_dir.glob(f"{info.get('id', '*')}.*"))
            if not candidates:
                raise YtDlpError("Файл аудио не найден после скачивания")
            raw_path = str(candidates[0])

        path = Path(str(raw_path))
        if not path.exists():
            raise YtDlpError(f"Файл аудио отсутствует: {path}")

        duration_raw = info.get("duration")
        duration = float(duration_raw) if duration_raw is not None else 0.0
        result = AudioDownload(
            path=path,
            duration=duration,
            format_name=str(info.get("ext") or path.suffix.lstrip(".")),
        )
        log.info("ytdlp.audio.ok", path=str(path), format=result.format_name)
        return result

    async def download_video(self, url: str, target_dir: Path) -> Path:
        """Скачивает исходное видео (mp4) для финального мультиплексирования при экспорте."""
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / "source_video.mp4"
        opts = self._opts(
            format="bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            merge_output_format="mp4",
            outtmpl=str(target_dir / "source_video.%(ext)s"),
            skip_download=False,
        )
        try:
            await asyncio.to_thread(self._download_blocking, opts, url)
        except Exception as exc:
            log.exception("ytdlp.video.failed", url=url)
            raise YtDlpError(f"Не удалось скачать видео для экспорта: {exc}") from exc

        if not out_path.exists():
            raise YtDlpError(f"Файл видео не найден после скачивания: {out_path}")
        return out_path

    async def resolve_video_stream_url(self, url: str) -> str:
        """Прямой URL видеопотока (combined mp4) для проксирования в `<video>`."""
        opts = self._opts(
            skip_download=True,
            format=(
                "best[ext=mp4][acodec!=none][vcodec!=none]"
                "/best[acodec!=none][vcodec!=none]/best"
            ),
        )
        try:
            info = await asyncio.to_thread(self._run_blocking, opts, url)
        except Exception as exc:
            log.exception("ytdlp.stream.failed", url=url)
            raise YtDlpError(f"Не удалось получить видеопоток: {exc}") from exc

        stream_url = info.get("url")
        if not stream_url:
            formats = info.get("formats") or []
            for fmt in reversed(formats):
                if fmt.get("url") and fmt.get("vcodec") not in (None, "none"):
                    stream_url = fmt["url"]
                    break
        if not stream_url:
            raise YtDlpError("Прямой URL видеопотока не найден")
        return str(stream_url)

    async def dump_info_json(self, url: str, target_dir: Path) -> Path:
        """Сохраняет info-dict в JSON (для отладки и истории)."""
        target_dir.mkdir(parents=True, exist_ok=True)
        opts = self._opts(skip_download=True)
        info = await asyncio.to_thread(self._run_blocking, opts, url)
        path = target_dir / f"{info.get('id', 'info')}.info.json"
        await asyncio.to_thread(
            path.write_text, json.dumps(info, ensure_ascii=False, indent=2), "utf-8"
        )
        return path


ytdlp_service = YtDlpService()

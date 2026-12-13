"""Redis Pub/Sub для стриминга событий готовности сегментов в SSE."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import redis.asyncio as aioredis

from app.core.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

EventType = Literal[
    "video.progress",
    "segment.ready",
    "track.completed",
    "track.failed",
    "heartbeat",
]


def channel_for_track(track_id: int) -> str:
    """Имя Redis-канала для дорожки перевода."""
    return f"dubbing:track:{track_id}"


@dataclass(slots=True)
class DubbingEvent:
    """Событие пайплайна, сериализуемое в SSE."""

    type: EventType
    track_id: int
    video_id: int
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat(timespec="milliseconds")
    )

    def to_json(self) -> str:
        return json.dumps(
            {
                "type": self.type,
                "track_id": self.track_id,
                "video_id": self.video_id,
                "payload": self.payload,
                "created_at": self.created_at,
            },
            ensure_ascii=False,
        )

    def to_sse(self) -> str:
        """Формат Server-Sent Events."""
        return f"event: {self.type}\ndata: {self.to_json()}\n\n"


class PubSubService:
    """Публикация и подписка на события пайплайна."""

    def __init__(self) -> None:
        self._publisher: aioredis.Redis | None = None
        self._lock = asyncio.Lock()

    async def _get_publisher(self) -> aioredis.Redis:
        if self._publisher is None:
            async with self._lock:
                if self._publisher is None:
                    self._publisher = aioredis.from_url(
                        settings.redis_url,
                        encoding="utf-8",
                        decode_responses=True,
                    )
        return self._publisher

    async def close(self) -> None:
        """Закрывает соединение публикатора при остановке приложения."""
        if self._publisher is not None:
            await self._publisher.aclose()
            self._publisher = None

    async def publish(self, event: DubbingEvent) -> None:
        """Публикует событие в канал дорожки; ошибки только логируются."""
        try:
            client = await self._get_publisher()
            await client.publish(channel_for_track(event.track_id), event.to_json())
        except Exception:
            log.exception(
                "pubsub.publish.failed",
                track_id=event.track_id,
                event_type=event.type,
            )

    async def publish_progress(
        self,
        track_id: int,
        video_id: int,
        stage: str,
        percent: float,
        message: str = "",
    ) -> None:
        """Публикует событие прогресса обработки."""
        await self.publish(
            DubbingEvent(
                type="video.progress",
                track_id=track_id,
                video_id=video_id,
                payload={
                    "stage": stage,
                    "percent": round(max(0.0, min(100.0, percent)), 2),
                    "message": message,
                },
            )
        )

    async def publish_segment_ready(
        self,
        track_id: int,
        video_id: int,
        segment_index: int,
        start: float,
        end: float,
        audio_url: str,
        original_text: str,
        translated_text: str,
    ) -> None:
        """Публикует готовность одного сегмента озвучки."""
        await self.publish(
            DubbingEvent(
                type="segment.ready",
                track_id=track_id,
                video_id=video_id,
                payload={
                    "segment_index": segment_index,
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "audio_url": audio_url,
                    "original_text": original_text,
                    "translated_text": translated_text,
                },
            )
        )

    async def publish_completed(
        self, track_id: int, video_id: int, audio_url: str
    ) -> None:
        """Публикует событие завершения дорожки."""
        await self.publish(
            DubbingEvent(
                type="track.completed",
                track_id=track_id,
                video_id=video_id,
                payload={"full_audio_url": audio_url},
            )
        )

    async def publish_failed(self, track_id: int, video_id: int, error: str) -> None:
        """Публикует событие ошибки пайплайна."""
        await self.publish(
            DubbingEvent(
                type="track.failed",
                track_id=track_id,
                video_id=video_id,
                payload={"error": error[:1000]},
            )
        )

    async def subscribe(
        self,
        track_id: int,
        *,
        heartbeat_seconds: float = 15.0,
    ) -> AsyncIterator[DubbingEvent]:
        """Подписка на канал дорожки с периодическим heartbeat."""
        client = aioredis.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
        )
        pubsub = client.pubsub()
        channel = channel_for_track(track_id)
        await pubsub.subscribe(channel)
        log.info("pubsub.subscribed", channel=channel)

        try:
            while True:
                try:
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True,
                        timeout=heartbeat_seconds,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("pubsub.get_message.failed", channel=channel)
                    message = None

                if message is None:
                    yield DubbingEvent(
                        type="heartbeat",
                        track_id=track_id,
                        video_id=0,
                        payload={},
                    )
                    continue

                raw = message.get("data")
                if not isinstance(raw, str):
                    continue

                try:
                    data = json.loads(raw)
                    yield DubbingEvent(
                        type=data["type"],
                        track_id=int(data.get("track_id", track_id)),
                        video_id=int(data.get("video_id", 0)),
                        payload=dict(data.get("payload") or {}),
                        created_at=str(data.get("created_at", "")),
                    )
                except (KeyError, ValueError, TypeError):
                    log.warning("pubsub.bad_message", channel=channel)
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()
            await client.aclose()
            log.info("pubsub.unsubscribed", channel=channel)


pubsub_service = PubSubService()

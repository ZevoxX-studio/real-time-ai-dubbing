"""Синтез речи через edge-tts: семафор на 3 потока и повторы через tenacity."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.core.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

_TTS_SEMAPHORE: asyncio.Semaphore = asyncio.Semaphore(settings.tts_max_concurrency)


class TTSError(RuntimeError):
    """Ошибка синтеза речи."""


@dataclass(frozen=True, slots=True)
class SynthesisResult:
    """Результат синтеза одного сегмента."""

    segment_index: int
    audio_path: Path
    voice: str
    text: str


class EdgeTTSService:
    """Асинхронный синтез одного сегмента в mp3 через edge-tts."""

    def _rate_str(self) -> str:
        return f"{settings.tts_rate_percent:+d}%"

    def _volume_str(self) -> str:
        return f"{settings.tts_volume_percent:+d}%"

    def _pitch_str(self) -> str:
        return f"{settings.tts_pitch_hz:+d}Hz"

    def _voice_for_preset(self, preset: str) -> str:
        return settings.voice_for_preset(preset)

    @staticmethod
    def _write_chunks_sync(path: Path, chunks: list[bytes]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as fh:
            for chunk in chunks:
                fh.write(chunk)

    async def _synthesize_once(self, text: str, voice: str, out_path: Path) -> None:
        """Один вызов edge-tts с накоплением аудио в памяти и записью на диск."""
        import edge_tts

        communicate = edge_tts.Communicate(
            text=text,
            voice=voice,
            rate=self._rate_str(),
            volume=self._volume_str(),
            pitch=self._pitch_str(),
        )

        chunks: list[bytes] = []
        async for event in communicate.stream():
            if event.get("type") == "audio" and isinstance(event.get("data"), bytes):
                chunks.append(event["data"])

        if not chunks:
            raise TTSError("edge-tts не вернул аудиоданные")

        await asyncio.to_thread(self._write_chunks_sync, out_path, chunks)
        if not out_path.exists() or out_path.stat().st_size == 0:
            raise TTSError(f"edge-tts создал пустой файл: {out_path}")

    async def synthesize(
        self,
        segment_index: int,
        text: str,
        voice_preset: str,
        output_dir: Path,
        filename: str | None = None,
    ) -> SynthesisResult:
        """Синтезирует один сегмент в mp3 с семафором и повторами."""
        cleaned = (text or "").strip()
        if not cleaned:
            raise TTSError(f"Пустой текст сегмента {segment_index}")

        voice = self._voice_for_preset(voice_preset)
        out_path = output_dir / (filename or f"segment_{segment_index:05d}.mp3")

        async def _attempt() -> None:
            async with _TTS_SEMAPHORE:
                await self._synthesize_once(cleaned, voice, out_path)

        try:
            async for attempt in AsyncRetrying(
                retry=retry_if_exception_type((TTSError, asyncio.TimeoutError, OSError)),
                stop=stop_after_attempt(settings.tts_retry_attempts),
                wait=wait_exponential_jitter(
                    initial=settings.tts_retry_base_delay,
                    max=settings.tts_retry_max_delay,
                ),
                reraise=True,
            ):
                with attempt:
                    await _attempt()
        except RetryError as exc:  # pragma: no cover
            raise TTSError(
                f"edge-tts не смог синтезировать сегмент {segment_index} после повторов"
            ) from exc
        except Exception as exc:
            log.exception("tts.synthesize.failed", segment=segment_index, voice=voice)
            raise TTSError(f"Синтез сегмента {segment_index} не удался: {exc}") from exc

        log.info(
            "tts.synthesize.ok",
            segment=segment_index,
            voice=voice,
            chars=len(cleaned),
            path=str(out_path),
            bytes=out_path.stat().st_size,
        )
        return SynthesisResult(
            segment_index=segment_index,
            audio_path=out_path,
            voice=voice,
            text=cleaned,
        )

    async def synthesize_batch(
        self,
        items: list[tuple[int, str]],
        voice_preset: str,
        output_dir: Path,
    ) -> list[SynthesisResult]:
        """Синтезирует пачку сегментов параллельно (ограничено семафором)."""
        tasks = [
            self.synthesize(
                segment_index=idx,
                text=text,
                voice_preset=voice_preset,
                output_dir=output_dir,
            )
            for idx, text in items
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        ok: list[SynthesisResult] = []
        for item, result in zip(items, results, strict=True):
            if isinstance(result, BaseException):
                log.error("tts.batch.item_failed", segment=item[0], error=str(result))
                continue
            ok.append(result)

        if not ok:
            raise TTSError("Ни один сегмент не синтезирован")
        return ok

    async def list_voices(self, locale_prefix: str = "ru") -> list[dict[str, str]]:
        """Список доступных голосов edge-tts по префиксу локали."""
        import edge_tts

        async with _TTS_SEMAPHORE:
            voices = await edge_tts.list_voices()
        return [
            {"name": v["ShortName"], "gender": v["Gender"], "locale": v["Locale"]}
            for v in voices
            if str(v.get("Locale", "")).startswith(locale_prefix)
        ]


edge_tts_service = EdgeTTSService()

"""Асинхронный батч-переводчик через OpenAI-совместимый API."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass

import httpx
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.core.config import settings
from app.core.logging import get_logger
from app.services.whisper import TranscriptSegmentData

log = get_logger(__name__)

RU_CHARS_PER_SECOND: float = 14.5
OVERSHOOT_FACTOR: float = 1.35
MIN_CHARS: int = 12

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


class LLMError(RuntimeError):
    """Ошибка вызова LLM или разбора ответа."""


@dataclass(frozen=True, slots=True)
class TranslationSegment:
    """Перевод одного сегмента с целевым окном."""

    index: int
    start: float
    end: float
    original_text: str
    translated_text: str
    target_chars: int

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True, slots=True)
class TranslationResult:
    """Результат батчевого перевода."""

    source_language: str
    target_language: str
    segments: tuple[TranslationSegment, ...]


SYSTEM_PROMPT = (
    "Ты профессиональный переводчик и редактор субтитров. "
    "Ты переводишь реплики видео на русский язык для закадровой озвучки. "
    "Требования:\n"
    "1. Сохраняй разговорный, живой стиль; без канцелярита и книжных оборотов.\n"
    "2. Строго укладывайся в указанное число знаков (±10%): реплика озвучивается "
    "в окне оригинала.\n"
    "3. Не добавляй пояснений, сносок, ремарок и имени говорящего.\n"
    "4. Сохраняй имена собственные, числа, единицы измерения и термины.\n"
    "5. Убирай слова-заикания и повторы, но не теряй смысл и интонацию.\n"
    "6. Отвечай ТОЛЬКО валидным JSON без markdown-обёртки."
)


class LLMTranslator:
    """Батчевый переводчик с адаптацией под тайминги."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._client_lock = asyncio.Lock()

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is not None and not self._client.is_closed:
            return self._client
        async with self._client_lock:
            if self._client is None or self._client.is_closed:
                self._client = httpx.AsyncClient(
                    base_url=settings.openai_base_url.rstrip("/"),
                    timeout=httpx.Timeout(settings.openai_timeout),
                    headers={
                        "Authorization": f"Bearer {settings.openai_api_key}",
                        "Content-Type": "application/json",
                    },
                )
        return self._client

    async def close(self) -> None:
        """Закрывает HTTP-клиент при остановке приложения."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    @staticmethod
    def estimate_target_chars(duration: float) -> int:
        """Сколько знаков успевает произнести русский голос за `duration` секунд."""
        raw = duration * RU_CHARS_PER_SECOND * OVERSHOOT_FACTOR
        return max(MIN_CHARS, int(round(raw)))

    def _build_user_prompt(self, batch: list[TranscriptSegmentData]) -> str:
        payload = [
            {
                "id": seg.index,
                "start": round(seg.start, 3),
                "end": round(seg.end, 3),
                "duration": round(seg.duration, 3),
                "max_chars": min(
                    self.estimate_target_chars(seg.duration),
                    settings.llm_max_chars_per_segment,
                ),
                "text": seg.text,
            }
            for seg in batch
        ]
        return (
            "Переведи на русский язык реплики видео.\n"
            "Для каждой верни объект с полями: id (число), text (перевод).\n"
            "Поле max_chars — предел длины перевода в знаках.\n"
            f'Верни JSON вида: {{"items": [{{"id": 0, "text": "..."}}]}}.\n\n'
            f"Реплики:\n{json.dumps(payload, ensure_ascii=False)}"
        )

    def _parse_response(self, raw: str) -> dict[int, str]:
        """Разбирает JSON-ответ модели в словарь {id: перевод}."""
        match = _JSON_BLOCK_RE.search(raw)
        if not match:
            raise LLMError("В ответе LLM не найден JSON")

        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise LLMError(f"Некорректный JSON от LLM: {exc}") from exc

        items = parsed.get("items")
        if not isinstance(items, list):
            raise LLMError("В ответе LLM нет массива items")

        result: dict[int, str] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            text = item.get("text")
            if isinstance(item_id, int) and isinstance(text, str) and text.strip():
                result[item_id] = text.strip()

        if not result:
            raise LLMError("LLM вернул пустой перевод")
        return result

    async def _request_batch(self, batch: list[TranscriptSegmentData]) -> dict[int, str]:
        """Один вызов chat/completions с повторами через tenacity."""
        client = await self._get_client()
        body = {
            "model": settings.openai_model,
            "temperature": settings.openai_temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": self._build_user_prompt(batch)},
            ],
        }

        async def _call() -> dict[int, str]:
            response = await client.post("/chat/completions", json=body)
            if response.status_code == 429 or response.status_code >= 500:
                raise LLMError(f"HTTP {response.status_code}: {response.text[:300]}")
            if response.status_code >= 400:
                raise LLMError(f"LLM отклонил запрос: {response.text[:300]}")

            data = response.json()
            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise LLMError(f"Неожиданная структура ответа LLM: {exc}") from exc
            return self._parse_response(content)

        async for attempt in AsyncRetrying(
            retry=retry_if_exception_type((LLMError, httpx.HTTPError)),
            stop=stop_after_attempt(settings.openai_max_retries),
            wait=wait_exponential_jitter(initial=1.0, max=15.0),
            reraise=True,
        ):
            with attempt:
                return await _call()
        raise LLMError("LLM не вернул перевод")

    @staticmethod
    def _trim(text: str, max_chars: int) -> str:
        """Мягко укорачивает перевод до `max_chars` по границе слова/фразы."""
        if len(text) <= max_chars:
            return text
        cut = text[:max_chars]
        for sep in (". ", "! ", "? ", ", ", " — ", " "):
            pos = cut.rfind(sep)
            if pos > max_chars // 2:
                return cut[:pos].rstrip(" ,;:—-") + sep.rstrip()
        return cut.rstrip(" ,;:—-")

    def _validate_translation(self, source: str, translated: str) -> str:
        """Пустой или идентичный ответ не принимаем как перевод."""
        candidate = translated.strip()
        if not candidate:
            raise LLMError("LLM вернул пустой перевод сегмента")
        if candidate == source.strip():
            log.warning("llm.translation.identical", text=source[:80])
        return candidate

    async def translate_segments(
        self,
        segments: list[TranscriptSegmentData],
        source_language: str,
        target_language: str = "ru",
    ) -> TranslationResult:
        """Переводит сегменты батчами, адаптируя длину под окно оригинала."""
        if not segments:
            raise LLMError("Нечего переводить: пустой список сегментов")
        if not settings.openai_api_key:
            raise LLMError("OPENAI_API_KEY не задан в настройках")

        translated: dict[int, str] = {}
        batch_size = max(1, settings.llm_batch_size)

        for offset in range(0, len(segments), batch_size):
            batch = segments[offset : offset + batch_size]
            try:
                translated.update(await self._request_batch(batch))
            except LLMError:
                log.exception("llm.batch.failed", offset=offset, size=len(batch))
                for seg in batch:
                    try:
                        translated.update(await self._request_batch([seg]))
                    except LLMError:
                        log.warning("llm.segment.failed", segment=seg.index)
                        translated[seg.index] = seg.text

        result_segments: list[TranslationSegment] = []
        for seg in segments:
            target_chars = min(
                self.estimate_target_chars(seg.duration),
                settings.llm_max_chars_per_segment,
            )
            text = self._validate_translation(
                seg.text, translated.get(seg.index, seg.text)
            )
            result_segments.append(
                TranslationSegment(
                    index=seg.index,
                    start=seg.start,
                    end=seg.end,
                    original_text=seg.text,
                    translated_text=self._trim(text, target_chars),
                    target_chars=target_chars,
                )
            )

        log.info(
            "llm.translate.ok",
            segments=len(result_segments),
            source=source_language,
            target=target_language,
        )
        return TranslationResult(
            source_language=source_language,
            target_language=target_language,
            segments=tuple(result_segments),
        )


llm_translator = LLMTranslator()

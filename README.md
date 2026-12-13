# Real-Time AI Video Voice-Over & Dubbing Platform

[![CI](https://github.com/ZevoxX-studio/real-time-ai-dubbing/actions/workflows/ci.yml/badge.svg)](https://github.com/ZevoxX-studio/real-time-ai-dubbing/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688.svg)](https://fastapi.tiangolo.com/)
[![React 18](https://img.shields.io/badge/React-18-61dafb.svg)](https://react.dev/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED.svg)](https://docs.docker.com/compose/)

Open-source платформа закадрового перевода видео в реальном времени:
распознавание речи, адаптивный перевод под тайминги, многоголосый русский
синтез и веб-плеер с автоматическим приглушением оригинальной дорожки
(audio ducking) — как в Яндекс Браузере, но полностью под вашим контролем.

## Как это работает

```mermaid
flowchart LR
    U["Пользователь: ссылка на видео"] --> API["FastAPI /api/v1"]
    API --> Q["Celery + Redis"]
    Q --> Y["yt-dlp: метаданные + аудио"]
    Y --> W["faster-whisper: сегменты + таймкоды"]
    W --> L["LLM: адаптивный перевод под тайминг"]
    L --> T["edge-tts: синтез сегмента"]
    T --> F["FFmpeg: loudnorm + atempo <= 1.30"]
    F --> DB[("PostgreSQL: тексты и чанки")]
    F --> R["Redis Pub/Sub"]
    R --> S["SSE /videos/{id}/events"]
    S --> P["React-плеер + Web Audio API"]
    P --> D["Audio Ducking: оригинал до 15%"]
```

## Стек

| Слой | Технологии |
|:--|:--|
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic v2, SSE |
| Очереди | Redis, Celery |
| БД | PostgreSQL 16, SQLAlchemy 2.0 (asyncpg), Alembic |
| Медиа/ML | yt-dlp, FFmpeg, faster-whisper (`small`, `int8`), edge-tts |
| Frontend | React 18, TypeScript, Vite, Tailwind CSS, Zustand, Web Audio API |
| Инфраструктура | Docker, Docker Compose, GitHub Actions, Pytest |

## Быстрый старт

```bash
git clone https://github.com/ZevoxX-studio/real-time-ai-dubbing.git
cd real-time-ai-dubbing
cp .env.example .env          # заполните OPENAI_API_KEY
docker compose up --build
```

| Сервис | Адрес |
|:--|:--|
| Frontend | http://localhost:5173 |
| API | http://localhost:8000 |
| Swagger UI | http://localhost:8000/docs |
| PostgreSQL | `localhost:5432` (dubbing/dubbing) |
| Redis | `localhost:6379` |

Миграции применяются автоматически при старте контейнера `backend`
(`alembic upgrade head` в команде сервиса).

## Обход антибот-защиты YouTube

Если yt-dlp возвращает `Sign in to confirm you're not a bot`:

1. Экспортируйте cookies из браузера в формате Netscape → `cookies.txt`
   (расширение «Get cookies.txt LOCALLY» подходит).
2. Положите файл рядом с проектом и укажите абсолютный путь:
   ```dotenv
   YT_COOKIES_FILE=/абсолютный/путь/cookies.txt
   ```
3. При необходимости задайте прокси:
   ```dotenv
   YT_PROXY_URL=socks5://user:pass@host:1080
   ```
4. Перезапустите сервисы:
   ```bash
   docker compose restart backend worker
   ```

Cookies и прокси передаются во все вызовы yt-dlp автоматически
(см. `settings.ytdlp_common_opts` в `app/core/config.py`).

## Переменные окружения

Полный список — в `backend/.env.example`. Ключевые:

| Переменная | Назначение | По умолчанию |
|:--|:--|:--|
| `OPENAI_API_KEY` | Ключ LLM для перевода | — |
| `OPENAI_BASE_URL` | OpenAI-совместимый эндпоинт | `https://api.openai.com/v1` |
| `WHISPER_MODEL_SIZE` | Модель Whisper | `small` |
| `WHISPER_COMPUTE_TYPE` | Точность инференса | `int8` |
| `TTS_VOICE_MALE` | Голос edge-tts (мужской) | `ru-RU-DmitryNeural` |
| `TTS_VOICE_FEMALE` | Голос edge-tts (женский) | `ru-RU-SvetlanaNeural` |
| `TTS_MAX_CONCURRENCY` | Параллельных TTS-потоков | `3` |
| `ATEMPO_MAX_RATE` | Макс. ускорение без «бурундука» | `1.30` |
| `YT_COOKIES_FILE` | Путь к cookies.txt | — |
| `YT_PROXY_URL` | Прокси для yt-dlp | — |

## Разработка без Docker

```bash
# Backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload

# Worker
celery -A app.workers.celery_app.celery_app worker -Q dubbing,default -l INFO

# Frontend
cd frontend
npm install
npm run dev
```

## Тесты и линтеры

```bash
cd backend
ruff check app tests
pytest --cov=app --cov-report=term-missing
```

CI (`.github/workflows/ci.yml`) запускает `ruff`, `alembic upgrade head`,
`pytest` с покрытием и сборку фронтенда на каждый push и pull request.

## Структура репозитория

```
backend/
  app/
    core/        конфигурация, логирование
    db/          Base, асинхронные сессии
    models/      SQLAlchemy-модели
    schemas/     Pydantic-схемы
    api/         роутеры FastAPI
    services/    yt-dlp, whisper, llm, tts, ffmpeg
    workers/     Celery-задачи
    realtime/    Redis Pub/Sub и SSE
  alembic/       миграции
  tests/         pytest
frontend/
  src/           React + TypeScript
```

## Roadmap

- [x] **Этап 1** — архитектура, Docker Compose, модели PostgreSQL, Alembic, CI, каркас фронтенда
- [x] **Этап 2** — yt-dlp (cookies/proxy), faster-whisper с VAD, батчевый LLM-перевод, edge-tts с семафором и retry, FFmpeg (`loudnorm` + `atempo ≤ 1.30`)
- [x] **Этап 3** — Celery-пайплайн, Redis Pub/Sub, SSE, Range-стриминг, экспорт MP4/MP3/SRT
- [x] **Этап 4** — React-плеер, Web Audio audio ducking, двуязычные субтитры, панель управления

## Лицензия

MIT — см. [LICENSE](LICENSE).

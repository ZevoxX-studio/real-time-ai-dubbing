/**
 * Главный экран: ввод ссылки, прогресс пайплайна через SSE и плеер.
 */

import { useState } from 'react';
import { DubbingPlayer } from '@/components/DubbingPlayer';
import { useDubbingStore } from '@/store/useDubbingStore';
import type { VoicePreset } from '@/types/dubbing';

const STAGE_LABELS: Record<string, string> = {
  idle: 'Ожидание',
  submitting: 'Отправляем задачу',
  starting: 'В очереди',
  downloaded: 'Аудио загружено',
  transcribed: 'Распознаём речь',
  translated: 'Переводим',
  synthesizing: 'Озвучиваем',
  completed: 'Готово',
  failed: 'Ошибка',
};

export default function App(): JSX.Element {
  const [url, setUrl] = useState('');
  const [voice, setVoice] = useState<VoicePreset>('female');

  const {
    startDubbing,
    openEventStream,
    reset,
    isSubmitting,
    stage,
    progress,
    message,
    error,
    video,
    track,
  } = useDubbingStore();

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = url.trim();
    if (!trimmed) return;

    const data = await startDubbing(trimmed, voice);
    if (data) openEventStream(data.events_url);
  };

  const busy =
    isSubmitting || (stage !== 'idle' && stage !== 'completed' && stage !== 'failed');

  return (
    <div className="mx-auto flex min-h-full max-w-4xl flex-col gap-6 p-6">
      <header className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">AI Dubbing</h1>
          <p className="text-sm text-slate-400">
            Закадровый перевод видео в реальном времени
          </p>
        </div>
        {video && (
          <button
            type="button"
            onClick={() => {
              reset();
              setUrl('');
            }}
            className="rounded-full bg-white/5 px-3 py-1.5 text-xs text-slate-300"
          >
            Новый ролик
          </button>
        )}
      </header>

      <form onSubmit={handleSubmit} className="rounded-2xl bg-panel p-4 ring-1 ring-white/5">
        <label htmlFor="video-url" className="mb-2 block text-xs font-medium text-slate-400">
          Ссылка на видео (YouTube, Vimeo, Rutube…)
        </label>
        <div className="flex flex-col gap-2 sm:flex-row">
          <input
            id="video-url"
            type="url"
            required
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://www.youtube.com/watch?v=..."
            className="flex-1 rounded-xl bg-black/40 px-4 py-2.5 text-sm text-white outline-none ring-1 ring-white/10 focus:ring-accent"
          />
          <select
            value={voice}
            onChange={(e) => setVoice(e.target.value as VoicePreset)}
            className="rounded-xl bg-black/40 px-3 py-2.5 text-sm text-white ring-1 ring-white/10"
            aria-label="Голос озвучки"
          >
            <option value="female">Женский</option>
            <option value="male">Мужской</option>
          </select>
          <button
            type="submit"
            disabled={busy}
            className="rounded-xl bg-accent px-5 py-2.5 text-sm font-semibold text-white disabled:opacity-50"
          >
            {busy ? 'Обработка…' : 'Озвучить'}
          </button>
        </div>
      </form>

      {(stage !== 'idle' || error) && (
        <section className="rounded-2xl bg-panel p-4 ring-1 ring-white/5">
          <div className="mb-2 flex items-center justify-between text-xs text-slate-400">
            <span>{STAGE_LABELS[stage] ?? stage}</span>
            <span className="tabular-nums">{Math.round(progress)}%</span>
          </div>
          <div className="h-2 overflow-hidden rounded-full bg-white/5">
            <div
              className="h-full rounded-full bg-accent transition-all"
              style={{ width: `${Math.min(100, Math.max(0, progress))}%` }}
            />
          </div>
          {message && <p className="mt-2 text-xs text-slate-500">{message}</p>}
          {error && <p className="mt-2 text-xs text-red-400">{error}</p>}
        </section>
      )}

      {track && <DubbingPlayer />}
    </div>
  );
}

/**
 * Плеер: HTML5 <video> с прокси-потоком, баланс громкости, субтитры и экспорт.
 */

import { useCallback, useEffect, useMemo, useRef } from 'react';
import { DuckingEngine } from '@/audio/duckingEngine';
import { useDubbingStore } from '@/store/useDubbingStore';
import type { ExportFormat } from '@/types/dubbing';

function formatTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '00:00';
  const total = Math.floor(seconds);
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return `${minutes.toString().padStart(2, '0')}:${rest.toString().padStart(2, '0')}`;
}

export function DubbingPlayer(): JSX.Element | null {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const engineRef = useRef<DuckingEngine | null>(null);

  const {
    video,
    track,
    segments,
    activeSegmentIndex,
    showSubtitles,
    currentTime,
    duration,
    isPlaying,
    balance,
    duckingEnabled,
    setBalance,
    toggleDucking,
    toggleSubtitles,
    setPlaying,
    setCurrentTime,
    setDuration,
    setVoice,
    exportUrl,
  } = useDubbingStore();

  const streamUrl = useMemo(
    () => (video ? `/api/v1/videos/${video.id}/stream` : null),
    [video],
  );

  // Движок создаётся на каждый новый ролик и уничтожается при смене
  useEffect(() => {
    const node = videoRef.current;
    if (!node || !streamUrl) return;

    const engine = new DuckingEngine(node, {
      originalVolume: balance,
      dubVolume: 1 - balance,
      enabled: duckingEnabled,
    });
    engineRef.current = engine;
    void engine.init();

    return () => {
      void engine.destroy();
      engineRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [streamUrl]);

  // Сегменты и предзагрузка аудиочанков
  useEffect(() => {
    const engine = engineRef.current;
    if (!engine) return;
    engine.setSegments(segments.filter((s) => s.isReady));
    const urls = segments.map((s) => s.audioUrl).filter((u): u is string => Boolean(u));
    if (urls.length > 0) void engine.preload(urls);
  }, [segments]);

  // Баланс и переключатель ducking
  useEffect(() => {
    engineRef.current?.updateOptions({
      originalVolume: balance,
      dubVolume: 1 - balance,
      enabled: duckingEnabled,
    });
  }, [balance, duckingEnabled]);

  const handleTimeUpdate = useCallback(() => {
    const node = videoRef.current;
    if (!node) return;
    setCurrentTime(node.currentTime);
  }, [setCurrentTime]);

  const handleSeekTo = useCallback(
    (seconds: number) => {
      const node = videoRef.current;
      if (!node) return;
      node.currentTime = Math.max(0, seconds);
      setCurrentTime(node.currentTime);
    },
    [setCurrentTime],
  );

  const togglePlay = useCallback(async () => {
    const node = videoRef.current;
    if (!node) return;
    if (node.paused) {
      await engineRef.current?.resume();
      await node.play();
    } else {
      node.pause();
    }
  }, []);

  const handleExport = useCallback(
    (format: ExportFormat) => {
      const url = exportUrl(format);
      if (url) window.open(url, '_blank', 'noopener');
    },
    [exportUrl],
  );

  if (!video || !track) return null;

  return (
    <div className="rounded-2xl bg-panel p-4 shadow-xl ring-1 ring-white/5">
      <div className="relative overflow-hidden rounded-xl bg-black">
        <video
          ref={videoRef}
          src={streamUrl ?? undefined}
          className="aspect-video w-full"
          controls={false}
          playsInline
          preload="metadata"
          onTimeUpdate={handleTimeUpdate}
          onLoadedMetadata={(e) => setDuration(e.currentTarget.duration)}
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
        />

        {showSubtitles && activeSegmentIndex >= 0 && segments[activeSegmentIndex] && (
          <div className="pointer-events-none absolute inset-x-4 bottom-4 text-center">
            <p className="text-sm text-slate-300/80">
              {segments[activeSegmentIndex].originalText}
            </p>
            <p className="text-lg font-semibold text-white drop-shadow">
              {segments[activeSegmentIndex].translatedText}
            </p>
          </div>
        )}
      </div>

      {track.status === 'failed' && (
        <p className="mt-3 rounded-lg bg-red-500/10 p-3 text-sm text-red-300">
          Ошибка обработки: {track.error_message ?? 'неизвестная причина'}
        </p>
      )}

      {/* Управление воспроизведением и перемотка */}
      <div className="mt-4 flex items-center gap-3">
        <button
          type="button"
          onClick={togglePlay}
          className="rounded-full bg-accent px-4 py-2 text-sm font-semibold text-white"
        >
          {isPlaying ? 'Пауза' : 'Смотреть'}
        </button>

        <span className="w-14 text-right text-xs tabular-nums text-slate-400">
          {formatTime(currentTime)}
        </span>
        <input
          type="range"
          min={0}
          max={duration || 0}
          step={0.1}
          value={currentTime}
          onChange={(e) => handleSeekTo(Number(e.target.value))}
          className="flex-1 accent-accent"
          aria-label="Перемотка"
        />
        <span className="w-14 text-xs tabular-nums text-slate-400">
          {formatTime(duration)}
        </span>
      </div>

      {/* Баланс громкости оригинал ↔ перевод */}
      <div className="mt-4 grid gap-1">
        <div className="flex justify-between text-xs text-slate-400">
          <span>Оригинал</span>
          <span className="tabular-nums">{Math.round((1 - balance) * 100)}%</span>
          <span className="text-slate-500">·</span>
          <span className="tabular-nums">{Math.round(balance * 100)}%</span>
          <span>Перевод</span>
        </div>
        <input
          type="range"
          min={0}
          max={100}
          step={1}
          value={Math.round(balance * 100)}
          onChange={(e) => setBalance(Number(e.target.value) / 100)}
          className="w-full accent-accent"
          aria-label="Баланс громкости"
        />
      </div>

      {/* Переключатели и экспорт */}
      <div className="mt-4 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={toggleDucking}
          className={`rounded-full px-3 py-1.5 text-xs font-medium ${
            duckingEnabled ? 'bg-accent/20 text-accent' : 'bg-white/5 text-slate-400'
          }`}
        >
          Ducking {duckingEnabled ? 'вкл' : 'выкл'}
        </button>
        <button
          type="button"
          onClick={toggleSubtitles}
          className={`rounded-full px-3 py-1.5 text-xs font-medium ${
            showSubtitles ? 'bg-accent/20 text-accent' : 'bg-white/5 text-slate-400'
          }`}
        >
          Субтитры {showSubtitles ? 'вкл' : 'выкл'}
        </button>

        <span className="mx-1 h-5 w-px bg-white/10" />

        <button
          type="button"
          onClick={() => void setVoice('female')}
          className={`rounded-full px-3 py-1.5 text-xs font-medium ${
            track.voice_preset === 'female'
              ? 'bg-accent/20 text-accent'
              : 'bg-white/5 text-slate-400'
          }`}
        >
          Женский голос
        </button>
        <button
          type="button"
          onClick={() => void setVoice('male')}
          className={`rounded-full px-3 py-1.5 text-xs font-medium ${
            track.voice_preset === 'male'
              ? 'bg-accent/20 text-accent'
              : 'bg-white/5 text-slate-400'
          }`}
        >
          Мужской голос
        </button>

        <span className="mx-1 h-5 w-px bg-white/10" />

        {(['mp4', 'mp3', 'srt'] as ExportFormat[]).map((format) => (
          <button
            key={format}
            type="button"
            disabled={track.status !== 'completed'}
            onClick={() => handleExport(format)}
            className="rounded-full bg-white/5 px-3 py-1.5 text-xs font-medium text-slate-200 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Скачать {format.toUpperCase()}
          </button>
        ))}
      </div>

      {/* Интерактивные двуязычные субтитры */}
      {segments.length > 0 && (
        <div className="mt-4 max-h-72 overflow-y-auto rounded-xl bg-black/30 p-2">
          {segments.map((segment, idx) => (
            <button
              key={segment.index}
              type="button"
              onClick={() => handleSeekTo(segment.start)}
              className={`mb-1 block w-full rounded-lg px-3 py-2 text-left transition ${
                idx === activeSegmentIndex
                  ? 'bg-accent/20 ring-1 ring-accent/40'
                  : 'hover:bg-white/5'
              }`}
            >
              <span className="mr-2 align-top text-[11px] tabular-nums text-slate-500">
                {formatTime(segment.start)}
              </span>
              <span className="text-xs text-slate-400">{segment.originalText}</span>
              <span className="mt-0.5 block text-sm text-slate-100">
                {segment.translatedText || '—'}
                {!segment.isReady && (
                  <span className="ml-2 text-[11px] text-amber-400">озвучивается…</span>
                )}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

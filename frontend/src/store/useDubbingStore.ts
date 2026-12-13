/**
 * Zustand-хранилище: состояние плеера, прогресс SSE, микширование.
 */

import { create } from 'zustand';
import type {
  DubbingCreateResponse,
  ExportFormat,
  PlayerSegment,
  TrackDto,
  VideoDto,
  VoicePreset,
} from '@/types/dubbing';

const API_BASE: string = import.meta.env.VITE_API_BASE_URL ?? '';

export type PipelineStage =
  | 'idle'
  | 'submitting'
  | 'starting'
  | 'downloaded'
  | 'transcribed'
  | 'translated'
  | 'synthesizing'
  | 'completed'
  | 'failed';

interface DubbingState {
  video: VideoDto | null;
  track: TrackDto | null;
  segments: PlayerSegment[];

  stage: PipelineStage;
  progress: number;
  message: string;
  error: string | null;
  isSubmitting: boolean;
  isEventStreamOpen: boolean;

  balance: number;
  originalVolume: number;
  dubVolume: number;
  duckingEnabled: boolean;
  isPlaying: boolean;
  currentTime: number;
  duration: number;
  activeSegmentIndex: number;
  showSubtitles: boolean;

  startDubbing: (url: string, voice: VoicePreset) => Promise<DubbingCreateResponse | null>;
  openEventStream: (eventsUrl: string) => void;
  closeEventStream: () => void;
  applyProgress: (percent: number, stage: PipelineStage, message?: string) => void;
  applySegmentReady: (payload: {
    segment_index: number;
    start: number;
    end: number;
    audio_url: string;
    original_text: string;
    translated_text: string;
  }) => void;
  applyCompleted: (fullAudioUrl: string) => void;
  applyFailed: (error: string) => void;

  setBalance: (balance: number) => void;
  setVoice: (voice: VoicePreset) => Promise<void>;
  toggleDucking: () => void;
  setPlaying: (isPlaying: boolean) => void;
  setCurrentTime: (currentTime: number) => void;
  setDuration: (duration: number) => void;
  setActiveSegment: (index: number) => void;
  toggleSubtitles: () => void;
  exportUrl: (format: ExportFormat) => string | null;
  reset: () => void;
}

const streamControllers = new Map<number, AbortController>();

function volumesFromBalance(balance: number): {
  originalVolume: number;
  dubVolume: number;
} {
  const clamped = Math.min(1, Math.max(0, balance));
  return { originalVolume: 1 - clamped, dubVolume: clamped };
}

export const useDubbingStore = create<DubbingState>((set, get) => ({
  video: null,
  track: null,
  segments: [],

  stage: 'idle',
  progress: 0,
  message: '',
  error: null,
  isSubmitting: false,
  isEventStreamOpen: false,

  balance: 0.5,
  originalVolume: 0.5,
  dubVolume: 0.5,
  duckingEnabled: true,
  isPlaying: false,
  currentTime: 0,
  duration: 0,
  activeSegmentIndex: -1,
  showSubtitles: true,

  async startDubbing(url, voice) {
    set({
      isSubmitting: true,
      error: null,
      stage: 'submitting',
      progress: 0,
      message: 'Отправляем задачу...',
    });

    try {
      const response = await fetch(`${API_BASE}/api/v1/dubbing`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url, voice_preset: voice, target_language: 'ru' }),
      });

      if (!response.ok) {
        const detail = await response.json().catch(() => ({ detail: 'Ошибка запроса' }));
        throw new Error(detail.detail ?? `HTTP ${response.status}`);
      }

      const data = (await response.json()) as DubbingCreateResponse;

      const segments: PlayerSegment[] = data.track.segments.map((s) => ({
        index: s.segment_index,
        start: s.start_time,
        end: s.end_time,
        originalText: s.original_text,
        translatedText: s.translated_text ?? '',
        audioUrl: s.audio_url,
        isReady: s.is_ready,
      }));

      set({
        video: data.video,
        track: data.track,
        segments,
        duration: data.video.duration ?? 0,
        stage: data.cached ? 'completed' : 'starting',
        progress: data.cached ? 100 : 0,
        message: data.cached ? 'Готово (из кеша)' : 'В очереди...',
        isSubmitting: false,
      });

      return data;
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Не удалось создать задачу';
      set({ isSubmitting: false, stage: 'failed', error: message });
      return null;
    }
  },

  openEventStream(eventsUrl) {
    const trackId = get().track?.id;
    if (!trackId) return;

    const previous = streamControllers.get(trackId);
    if (previous) previous.abort();

    const controller = new AbortController();
    streamControllers.set(trackId, controller);

    set({ isEventStreamOpen: true, error: null });

    const url = eventsUrl.startsWith('http') ? eventsUrl : `${API_BASE}${eventsUrl}`;

    void (async () => {
      try {
        const response = await fetch(url, {
          signal: controller.signal,
          headers: { Accept: 'text/event-stream' },
        });
        if (!response.ok || !response.body) {
          throw new Error(`SSE HTTP ${response.status}`);
        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';

        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });

          let boundary = buffer.indexOf('\n\n');
          while (boundary !== -1) {
            const rawEvent = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            handleRawEvent(rawEvent, get, set);
            boundary = buffer.indexOf('\n\n');
          }
        }
      } catch (err) {
        if (controller.signal.aborted) return;
        const message = err instanceof Error ? err.message : 'Обрыв SSE';
        set({ error: message, isEventStreamOpen: false });
      } finally {
        set({ isEventStreamOpen: false });
      }
    })();
  },

  closeEventStream() {
    const trackId = get().track?.id;
    if (trackId) {
      const controller = streamControllers.get(trackId);
      if (controller) {
        controller.abort();
        streamControllers.delete(trackId);
      }
    }
    set({ isEventStreamOpen: false });
  },

  applyProgress(percent, stage, message) {
    set({ progress: percent, stage, message: message ?? get().message });
  },

  applySegmentReady(payload) {
    const segments = [...get().segments];
    const existing = segments.findIndex((s) => s.index === payload.segment_index);
    const updated: PlayerSegment = {
      index: payload.segment_index,
      start: payload.start,
      end: payload.end,
      originalText: payload.original_text,
      translatedText: payload.translated_text,
      audioUrl: payload.audio_url,
      isReady: true,
    };
    if (existing >= 0) {
      segments[existing] = { ...segments[existing], ...updated };
    } else {
      segments.push(updated);
    }
    segments.sort((a, b) => a.index - b.index);
    set({ segments });
  },

  applyCompleted(fullAudioUrl) {
    const track = get().track;
    set({
      stage: 'completed',
      progress: 100,
      message: 'Готово',
      track:
        track !== null
          ? { ...track, status: 'completed', full_audio_url: fullAudioUrl }
          : track,
    });
  },

  applyFailed(error) {
    const track = get().track;
    set({
      stage: 'failed',
      error,
      track: track !== null ? { ...track, status: 'failed', error_message: error } : track,
    });
  },

  setBalance(balance) {
    const clamped = Math.min(1, Math.max(0, balance));
    const { originalVolume, dubVolume } = volumesFromBalance(clamped);
    set({ balance: clamped, originalVolume, dubVolume });
  },

  async setVoice(voice) {
    const { video, track } = get();
    if (!video || !track) return;
    if (track.voice_preset === voice) return;

    const data = await get().startDubbing(video.original_url, voice);
    if (data) {
      set({ track: data.track, video: data.video });
      get().openEventStream(data.events_url);
    }
  },

  toggleDucking() {
    set({ duckingEnabled: !get().duckingEnabled });
  },

  setPlaying(isPlaying) {
    set({ isPlaying });
  },

  setCurrentTime(currentTime) {
    const segments = get().segments;
    const active = segments.findIndex(
      (s) => currentTime >= s.start && currentTime < s.end,
    );
    set({ currentTime, activeSegmentIndex: active });
  },

  setDuration(duration) {
    set({ duration });
  },

  setActiveSegment(index) {
    set({ activeSegmentIndex: index });
  },

  toggleSubtitles() {
    set({ showSubtitles: !get().showSubtitles });
  },

  exportUrl(format) {
    const track = get().track;
    if (!track || track.status !== 'completed') return null;
    return `${API_BASE}/api/v1/dubbing/${track.id}/export?format=${format}`;
  },

  reset() {
    get().closeEventStream();
    set({
      video: null,
      track: null,
      segments: [],
      stage: 'idle',
      progress: 0,
      message: '',
      error: null,
      isSubmitting: false,
      isPlaying: false,
      currentTime: 0,
      duration: 0,
      activeSegmentIndex: -1,
    });
  },
}));

/** Разбирает одно SSE-сообщение и применяет его к стору. */
function handleRawEvent(
  raw: string,
  get: () => DubbingState,
  set: (partial: Partial<DubbingState>) => void,
): void {
  const lines = raw.split('\n');
  let eventType = 'message';
  let dataLine = '';

  for (const line of lines) {
    if (line.startsWith('event:')) {
      eventType = line.slice(6).trim();
    } else if (line.startsWith('data:')) {
      dataLine += line.slice(5).trim();
    }
  }

  if (!dataLine) return;

  try {
    const parsed = JSON.parse(dataLine) as {
      type?: string;
      payload?: Record<string, unknown>;
    };
    const type = parsed.type ?? eventType;
    const payload = (parsed.payload ?? {}) as Record<string, unknown>;
    const state = get();

    switch (type) {
      case 'video.progress':
        state.applyProgress(
          Number(payload.percent ?? 0),
          (payload.stage as PipelineStage) ?? 'starting',
          typeof payload.message === 'string' ? payload.message : undefined,
        );
        break;
      case 'segment.ready':
        state.applySegmentReady({
          segment_index: Number(payload.segment_index ?? 0),
          start: Number(payload.start ?? 0),
          end: Number(payload.end ?? 0),
          audio_url: String(payload.audio_url ?? ''),
          original_text: String(payload.original_text ?? ''),
          translated_text: String(payload.translated_text ?? ''),
        });
        break;
      case 'track.completed':
        state.applyCompleted(String(payload.full_audio_url ?? ''));
        state.closeEventStream();
        break;
      case 'track.failed':
        state.applyFailed(String(payload.error ?? 'Ошибка обработки'));
        state.closeEventStream();
        break;
      case 'heartbeat':
      case 'stream.end':
        break;
      case 'error':
        set({ error: 'SSE сообщил об ошибке' });
        break;
      default:
        break;
    }
  } catch {
    set({ error: 'Некорректное SSE-сообщение' });
  }
}

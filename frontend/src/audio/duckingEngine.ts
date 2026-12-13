/**
 * Web Audio: ducking оригинала + синхронный запуск чанков перевода.
 *
 * <video> → MediaElementSource → originalGain ─┐
 *                                              ├→ masterGain → destination
 * AudioBufferSource (чанки) → dubGain ─────────┘
 */

export interface DuckingEngineOptions {
  originalVolume: number;
  dubVolume: number;
  enabled: boolean;
  duckLevel: number;
  leadTime: number;
  fadeTime: number;
}

export interface PlayerSegmentLike {
  index: number;
  start: number;
  end: number;
  audioUrl: string | null;
  isReady: boolean;
}

const DEFAULTS: DuckingEngineOptions = {
  originalVolume: 1,
  dubVolume: 1,
  enabled: true,
  duckLevel: 0.15,
  leadTime: 0.15,
  fadeTime: 0.12,
};

export class DuckingEngine {
  private readonly video: HTMLVideoElement;
  private readonly options: DuckingEngineOptions;

  private ctx: AudioContext | null = null;
  private originalSource: MediaElementAudioSourceNode | null = null;
  private originalGain: GainNode | null = null;
  private dubGain: GainNode | null = null;
  private masterGain: GainNode | null = null;

  private readonly bufferCache = new Map<string, AudioBuffer>();
  private readonly activeSources = new Map<number, AudioBufferSourceNode>();
  private segments: PlayerSegmentLike[] = [];
  private isDucking = false;
  private timeUpdateHandler: (() => void) | null = null;
  private destroyed = false;

  constructor(video: HTMLVideoElement, options: Partial<DuckingEngineOptions> = {}) {
    this.video = video;
    this.options = { ...DEFAULTS, ...options };
  }

  async init(): Promise<void> {
    if (this.ctx || this.destroyed) return;
    const AudioCtor =
      window.AudioContext ??
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;

    this.ctx = new AudioCtor({ latencyHint: 'interactive' });
    this.originalSource = this.ctx.createMediaElementSource(this.video);
    this.originalGain = this.ctx.createGain();
    this.dubGain = this.ctx.createGain();
    this.masterGain = this.ctx.createGain();

    this.originalGain.gain.value = this.options.originalVolume;
    this.dubGain.gain.value = this.options.dubVolume;
    this.masterGain.gain.value = 1;

    this.originalSource.connect(this.originalGain);
    this.originalGain.connect(this.masterGain);
    this.dubGain.connect(this.masterGain);
    this.masterGain.connect(this.ctx.destination);

    this.timeUpdateHandler = () => this.tick();
    this.video.addEventListener('timeupdate', this.timeUpdateHandler);
    this.video.addEventListener('seeking', this.handleSeeking);
    this.video.addEventListener('play', this.handlePlay);
    this.video.addEventListener('pause', this.handlePause);
    this.video.addEventListener('ratechange', this.handleRateChange);
  }

  setSegments(segments: PlayerSegmentLike[]): void {
    this.segments = [...segments].sort((a, b) => a.start - b.start);
  }

  updateOptions(partial: Partial<DuckingEngineOptions>): void {
    Object.assign(this.options, partial);
    if (!this.ctx || !this.originalGain || !this.dubGain) return;

    const base = this.isDucking
      ? this.options.originalVolume * this.options.duckLevel
      : this.options.originalVolume;
    this.rampGain(this.originalGain, base, this.options.fadeTime);
    this.rampGain(this.dubGain, this.options.dubVolume, this.options.fadeTime);
  }

  async preload(urls: string[]): Promise<void> {
    if (!this.ctx) await this.init();
    if (!this.ctx) return;
    const ctx = this.ctx;

    await Promise.all(
      urls
        .filter((url) => url && !this.bufferCache.has(url))
        .map(async (url) => {
          try {
            const response = await fetch(url);
            if (!response.ok) return;
            const arrayBuffer = await response.arrayBuffer();
            const buffer = await ctx.decodeAudioData(arrayBuffer);
            this.bufferCache.set(url, buffer);
          } catch {
            // Один сбой не должен ломать остальные чанки
          }
        }),
    );
  }

  async resume(): Promise<void> {
    if (this.ctx && this.ctx.state === 'suspended') {
      await this.ctx.resume();
    }
  }

  private rampGain(node: GainNode, target: number, duration: number): void {
    if (!this.ctx) return;
    const now = this.ctx.currentTime;
    const value = Math.max(0, Math.min(1, target));
    node.gain.cancelScheduledValues(now);
    node.gain.setValueAtTime(node.gain.value, now);
    node.gain.linearRampToValueAtTime(value, now + Math.max(0.01, duration));
  }

  private handleSeeking = (): void => {
    this.stopAllSources();
    this.isDucking = false;
    if (this.originalGain) {
      this.rampGain(this.originalGain, this.options.originalVolume, 0.05);
    }
  };

  private handlePlay = (): void => {
    void this.resume();
  };

  private handlePause = (): void => {
    this.stopAllSources();
    this.isDucking = false;
    if (this.originalGain) {
      this.rampGain(this.originalGain, this.options.originalVolume, this.options.fadeTime);
    }
  };

  private handleRateChange = (): void => {
    this.stopAllSources();
  };

  private tick(): void {
    if (!this.ctx || !this.originalGain || !this.dubGain) return;
    if (this.video.paused || this.video.seeking) return;

    const t = this.video.currentTime;
    const current = this.findSegmentAt(t);
    const upcoming = this.findSegmentStartingWithin(t, this.options.leadTime);

    if (current || upcoming) {
      // Приглушаем оригинал за leadTime до начала фразы и держим во время неё
      if (!this.isDucking && this.options.enabled) {
        this.isDucking = true;
        this.rampGain(
          this.originalGain,
          this.options.originalVolume * this.options.duckLevel,
          this.options.fadeTime,
        );
      }
      if (current && !this.activeSources.has(current.index) && current.audioUrl) {
        this.playChunk(current);
      }
    } else if (this.isDucking) {
      // Пауза в речи — возвращаем оригинал к базовому уровню
      this.isDucking = false;
      this.rampGain(this.originalGain, this.options.originalVolume, this.options.fadeTime);
    }
  }

  private findSegmentAt(time: number): PlayerSegmentLike | null {
    for (const seg of this.segments) {
      if (time >= seg.start && time < seg.end) return seg;
    }
    return null;
  }

  private findSegmentStartingWithin(
    time: number,
    window: number,
  ): PlayerSegmentLike | null {
    for (const seg of this.segments) {
      if (seg.start >= time && seg.start - time <= window) return seg;
    }
    return null;
  }

  private playChunk(segment: PlayerSegmentLike): void {
    if (!this.ctx || !this.dubGain || !segment.audioUrl) return;
    const buffer = this.bufferCache.get(segment.audioUrl);
    if (!buffer) {
      void this.preload([segment.audioUrl]).then(() => {
        if (!this.activeSources.has(segment.index)) this.playChunk(segment);
      });
      return;
    }

    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    source.playbackRate.value = this.video.playbackRate || 1;
    source.connect(this.dubGain);

    // Если вошли в середину сегмента (перемотка) — стартуем с нужного смещения
    const offset = Math.max(0, this.video.currentTime - segment.start);
    source.start(this.ctx.currentTime + 0.01, offset);

    this.activeSources.set(segment.index, source);
    source.onended = () => {
      if (this.activeSources.get(segment.index) === source) {
        this.activeSources.delete(segment.index);
      }
    };
  }

  private stopAllSources(): void {
    for (const source of this.activeSources.values()) {
      try {
        source.stop();
      } catch {
        // Источник мог уже остановиться — это штатно
      }
    }
    this.activeSources.clear();
  }

  async destroy(): Promise<void> {
    this.destroyed = true;
    this.stopAllSources();

    if (this.timeUpdateHandler) {
      this.video.removeEventListener('timeupdate', this.timeUpdateHandler);
      this.timeUpdateHandler = null;
    }
    this.video.removeEventListener('seeking', this.handleSeeking);
    this.video.removeEventListener('play', this.handlePlay);
    this.video.removeEventListener('pause', this.handlePause);
    this.video.removeEventListener('ratechange', this.handleRateChange);

    this.originalSource?.disconnect();
    this.originalGain?.disconnect();
    this.dubGain?.disconnect();
    this.masterGain?.disconnect();

    if (this.ctx && this.ctx.state !== 'closed') {
      await this.ctx.close();
    }
    this.ctx = null;
  }
}

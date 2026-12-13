/**
 * Типы данных API озвучки. Совпадают со схемами backend/app/schemas/video.py.
 */

export type VoicePreset = 'male' | 'female';
export type VideoStatus = 'queued' | 'processing' | 'completed' | 'failed';
export type TrackStatus = 'processing' | 'completed' | 'failed';

export interface SegmentDto {
  segment_index: number;
  start_time: number;
  end_time: number;
  original_text: string;
  translated_text: string | null;
  is_ready: boolean;
  audio_url: string | null;
}

export interface TrackDto {
  id: number;
  video_id: number;
  target_language: string;
  voice_preset: VoicePreset;
  status: TrackStatus;
  full_audio_url: string | null;
  error_message: string | null;
  created_at: string;
  segments: SegmentDto[];
}

export interface VideoDto {
  id: number;
  platform: string;
  external_video_id: string;
  original_url: string;
  title: string | null;
  duration: number | null;
  thumbnail_url: string | null;
  status: VideoStatus;
  error_message: string | null;
  created_at: string;
}

export interface DubbingCreateResponse {
  video: VideoDto;
  track: TrackDto;
  events_url: string;
  stream_url: string;
  cached: boolean;
}

export interface DubbingCreateRequest {
  url: string;
  voice_preset: VoicePreset;
  target_language?: string;
}

export interface StatusResponse {
  video_id: number;
  track_id: number;
  video_status: string;
  track_status: string;
  segments_total: number;
  segments_ready: number;
  progress_percent: number;
  full_audio_url: string | null;
}

export type SSEEventType =
  | 'video.progress'
  | 'segment.ready'
  | 'track.completed'
  | 'track.failed'
  | 'heartbeat'
  | 'error'
  | 'stream.end';

export interface BaseSSEEvent {
  type: SSEEventType;
  track_id: number;
  video_id: number;
  created_at: string;
  payload: Record<string, unknown>;
}

export interface ProgressEvent extends BaseSSEEvent {
  type: 'video.progress';
  payload: {
    stage: string;
    percent: number;
    message?: string;
  };
}

export interface SegmentReadyEvent extends BaseSSEEvent {
  type: 'segment.ready';
  payload: {
    segment_index: number;
    start: number;
    end: number;
    audio_url: string;
    original_text: string;
    translated_text: string;
  };
}

export interface TrackCompletedEvent extends BaseSSEEvent {
  type: 'track.completed';
  payload: {
    full_audio_url: string;
  };
}

export interface TrackFailedEvent extends BaseSSEEvent {
  type: 'track.failed';
  payload: {
    error: string;
  };
}

export type DubbingEvent =
  | ProgressEvent
  | SegmentReadyEvent
  | TrackCompletedEvent
  | TrackFailedEvent
  | BaseSSEEvent;

export type ExportFormat = 'mp4' | 'mp3' | 'srt';

export interface PlayerSegment {
  index: number;
  start: number;
  end: number;
  originalText: string;
  translatedText: string;
  audioUrl: string | null;
  isReady: boolean;
  buffer?: AudioBuffer;
}

export type JobStatus =
  | "queued"
  | "downloading"
  | "transcribing"
  | "scoring"
  | "rendering"
  | "completed"
  | "failed";

export type ClipStatus = "queued" | "rendering" | "ready" | "failed";

export interface Word {
  /** Stable index inside the clip's word window; used to address caption edits. */
  i: number;
  text: string;
  /** Seconds from the start of the source video. */
  start: number;
  end: number;
}

export interface Clip {
  id: string;
  rank: number;
  title: string;
  hook: string;
  reason: string;
  virality_score: number;
  start_time: number;
  end_time: number;
  original_start: number;
  original_end: number;
  duration: number;
  transcript_slice: string;
  words: Word[];
  caption_style: string;
  status: ClipStatus;
  progress: number;
  error: string | null;
  /** Increments on every successful render; used to bust the video cache. */
  version: number;
  crop_mode: "face" | "center" | "full" | null;
  has_video: boolean;
  has_thumbnail: boolean;
}

export interface Job {
  id: string;
  status: JobStatus;
  progress: number;
  step_progress: number;
  message: string;
  error: { code: string; message: string } | null;
  warnings: string[];
  source: { type: "youtube" | "upload"; url?: string; label: string };
  settings: { target_length: number; caption_style: string };
  video: { title: string; duration: number; width: number; height: number; fps: number } | null;
  scorer: { provider: string; model: string | null } | null;
  clips: Clip[];
  created_at: number;
  updated_at: number;
  rev: number;
}

export interface JobSummary {
  id: string;
  status: JobStatus;
  title: string;
  source_type: "youtube" | "upload";
  clip_count: number;
  created_at: number;
}

export interface Health {
  ok: boolean;
  ffmpeg: { ok: boolean; version: string | null; problem: string | null };
  llm: { provider: string; model: string | null; configured: boolean };
  transcriber: { mode: string; model: string };
  face_tracking: boolean;
  limits: {
    max_upload_mb: number;
    max_video_minutes: number;
    min_clip_seconds: number;
    trim_limit_seconds: number;
    min_trim_clip_seconds: number;
    upload_extensions: string[];
  };
  target_lengths: number[];
  caption_styles: { id: string; label: string }[];
}

export interface ClipPatch {
  start_time?: number;
  end_time?: number;
  caption_style?: string;
  title?: string;
  words?: { i: number; text: string }[];
}

export interface NewJobInput {
  youtubeUrl?: string;
  file?: File;
  targetLength: number;
  captionStyle: string;
}

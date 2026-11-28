"use client";

import type { Job, JobStatus } from "@/lib/types";

const ORDER: JobStatus[] = ["downloading", "transcribing", "scoring", "rendering"];

interface Props {
  job: Job;
  offline: boolean;
  onCancel: () => void;
  onStartOver: () => void;
}

function stepLabels(job: Job): Record<string, string> {
  return {
    downloading: job.source.type === "youtube" ? "Downloading" : "Importing",
    transcribing: "Transcribing",
    scoring: "Finding viral hooks",
    rendering: "Rendering 9:16 clips",
  };
}

/** What the person can do about each failure. The server message says what happened. */
const NEXT_STEP: Record<string, string> = {
  no_speech: "Try a video where people talk: an interview, podcast, talk or vlog.",
  too_short: "Pick a longer video.",
  too_long: "Trim the video first, or raise MAX_VIDEO_MINUTES in backend/.env.",
  download_failed: "Check that the video is public and plays in your browser, or download it yourself and upload the file.",
  invalid_source: "Export the video as MP4 (H.264 + AAC) and upload it again.",
  ffmpeg_missing: "Install FFmpeg, open a new terminal, restart the backend, then start again.",
  ffmpeg_failed: "Re-export the source as MP4 (H.264 + AAC) and try again. The backend log has the full FFmpeg output.",
  transcription_failed: "Check the Whisper settings in backend/.env, then start again.",
  no_clips: "Try a shorter clip length, or a video with longer stretches of speech.",
  interrupted: "Start the video again.",
};

export default function ProcessingView({ job, offline, onCancel, onStartOver }: Props) {
  const labels = stepLabels(job);
  const failed = job.status === "failed";
  const activeIndex = ORDER.indexOf(job.status);
  const title = job.video?.title ?? job.source.label;

  return (
    <section className="mx-auto w-full max-w-3xl px-5 py-14 sm:py-20" aria-live="polite">
      <p className="truncate text-sm text-mute" title={title}>
        {title}
      </p>
      <h1 className="mt-2 font-display text-3xl font-bold tracking-tight sm:text-4xl">
        {failed ? "This video couldn't be clipped" : job.status === "queued" ? "Waiting in line" : labels[job.status]}
      </h1>

      {!failed && (
        <>
          <ol className="mt-10 grid grid-cols-4 gap-1.5">
            {ORDER.map((step, index) => {
              const done = activeIndex > index;
              const active = activeIndex === index;
              const fill = done ? 100 : active ? job.step_progress : 0;
              return (
                <li key={step} aria-current={active ? "step" : undefined}>
                  <div
                    className="h-2 overflow-hidden rounded-sm bg-raised"
                    role="progressbar"
                    aria-label={labels[step]}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={Math.round(fill)}
                  >
                    <div
                      className={`h-full transition-[width] duration-300 ${done ? "bg-cue/45" : "bg-cue"}`}
                      style={{ width: `${fill}%` }}
                    />
                  </div>
                  <p
                    className={`mt-2.5 text-xs leading-snug sm:text-sm ${
                      active ? "font-semibold text-paper" : done ? "text-mute" : "text-mute/60"
                    }`}
                  >
                    <span className="tnum mr-1.5">{index + 1}</span>
                    {labels[step]}
                  </p>
                </li>
              );
            })}
          </ol>

          <div className="mt-10 flex items-baseline justify-between gap-4 border-t border-line pt-5">
            <p className="text-sm text-mute">
              {job.status === "queued" ? "Another video is processing. This one starts when it finishes." : job.message}
            </p>
            <p className="tnum font-display text-2xl font-bold">{Math.round(job.progress)}%</p>
          </div>

          {offline && (
            <p role="status" className="notice mt-5">
              Lost contact with the processing server. Reconnecting.
            </p>
          )}

          <button type="button" className="btn-quiet mt-8 -ml-3" onClick={onCancel}>
            Cancel and delete this video
          </button>
        </>
      )}

      {failed && (
        <div className="mt-8">
          <div role="alert" className="rounded-md border border-hot/40 bg-hot/10 px-4 py-4">
            <p className="text-[15px] leading-relaxed">{job.error?.message ?? "Processing stopped unexpectedly."}</p>
            {job.error && NEXT_STEP[job.error.code] && (
              <p className="mt-2 text-sm leading-relaxed text-mute">{NEXT_STEP[job.error.code]}</p>
            )}
          </div>
          <button type="button" className="btn-primary mt-6" onClick={onStartOver}>
            Try another video
          </button>
        </div>
      )}
    </section>
  );
}

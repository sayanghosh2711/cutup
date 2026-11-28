"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { clipThumbUrl, downloadAllUrl } from "@/lib/api";
import { clock, secondsLabel } from "@/lib/format";
import type { Clip, Health, Job } from "@/lib/types";
import ClipEditor from "./ClipEditor";
import ClipPlayer from "./ClipPlayer";
import ScoreBadge from "./ScoreBadge";

const FALLBACK_STYLES = [
  { id: "bold_yellow_pop", label: "Bold Yellow Pop" },
  { id: "clean_white", label: "Clean White" },
  { id: "minimal", label: "Minimal" },
];

interface Props {
  job: Job;
  health: Health | null;
  onJobUpdate: (job: Job) => void;
  onNewVideo: () => void;
}

function scorerLabel(job: Job): string {
  if (!job.scorer || job.scorer.provider === "heuristic") return "Scored by the built-in scorer";
  const names: Record<string, string> = { anthropic: "Anthropic", openai: "OpenAI", gemini: "Gemini" };
  const provider = names[job.scorer.provider] ?? job.scorer.provider;
  return job.scorer.model ? `Scored by ${provider} (${job.scorer.model})` : `Scored by ${provider}`;
}

function ClipRow({ jobId, clip, selected, onSelect }: { jobId: string; clip: Clip; selected: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={`flex w-[17rem] shrink-0 items-stretch gap-3 rounded-lg border p-2.5 text-left transition-colors lg:w-full ${
        selected ? "border-cue bg-cue/[0.07]" : "border-line bg-panel hover:border-mute"
      }`}
    >
      <span className="relative block aspect-[9/16] w-12 shrink-0 overflow-hidden rounded bg-raised">
        {clip.has_thumbnail && (
          // Thumbnails come from the local API, so next/image optimisation adds nothing here.
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={clipThumbUrl(jobId, clip.id, clip.version)}
            alt=""
            className="h-full w-full object-cover"
            loading="lazy"
          />
        )}
      </span>
      <span className="flex min-w-0 flex-1 flex-col justify-between gap-1.5">
        <span className="line-clamp-2 text-sm font-semibold leading-snug">
          <span className="tnum mr-1.5 text-mute">{clip.rank}</span>
          {clip.title}
        </span>
        <span className="tnum text-xs text-mute">
          {clip.status === "rendering"
            ? `Rendering ${Math.round(clip.progress)}%`
            : clip.status === "failed" && !clip.has_video
              ? "Didn't render"
              : `${secondsLabel(clip.duration)} from ${clock(clip.start_time)}`}
        </span>
      </span>
      <span className="shrink-0 self-start">
        <ScoreBadge score={clip.virality_score} />
      </span>
    </button>
  );
}

export default function ClipsDashboard({ job, health, onJobUpdate, onNewVideo }: Props) {
  const clips = useMemo(
    () => [...job.clips].sort((a, b) => b.virality_score - a.virality_score || a.rank - b.rank),
    [job.clips],
  );
  const [selectedId, setSelectedId] = useState<string | null>(clips[0]?.id ?? null);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    if (!clips.some((c) => c.id === selectedId)) setSelectedId(clips[0]?.id ?? null);
  }, [clips, selectedId]);

  const selected = clips.find((c) => c.id === selectedId) ?? clips[0];
  const readyCount = clips.filter((c) => c.has_video).length;
  const title = job.video?.title ?? job.source.label;

  const seek = (seconds: number) => {
    const video = videoRef.current;
    if (!video) return;
    video.currentTime = Math.max(0, seconds);
  };

  return (
    <section className="mx-auto w-full max-w-[1500px] px-4 py-6 sm:px-6 lg:py-8">
      <header className="flex flex-wrap items-end justify-between gap-x-6 gap-y-4 border-b border-line pb-5">
        <div className="min-w-0">
          <h1 className="truncate font-display text-2xl font-bold tracking-tight sm:text-3xl" title={title}>
            {title}
          </h1>
          <p className="mt-1.5 text-sm text-mute">
            {clips.length} clip{clips.length === 1 ? "" : "s"}, ranked by virality score. {scorerLabel(job)}.
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap gap-2">
          {readyCount > 0 ? (
            <a className="btn-primary" href={downloadAllUrl(job.id)} download>
              Download all (ZIP)
            </a>
          ) : (
            <span className="btn-primary cursor-not-allowed opacity-45" aria-disabled="true">
              Download all (ZIP)
            </span>
          )}
          <button type="button" className="btn-secondary" onClick={onNewVideo}>
            New video
          </button>
        </div>
      </header>

      {job.warnings.length > 0 && (
        <ul className="mt-4 space-y-2">
          {job.warnings.map((warning) => (
            <li key={warning} className="notice">
              {warning}
            </li>
          ))}
        </ul>
      )}

      {selected ? (
        <div className="mt-6 grid gap-6 lg:grid-cols-[19rem_minmax(0,1fr)_25rem] lg:gap-8">
          <nav aria-label="Clips, best first" className="min-w-0">
            <div className="flex gap-2.5 overflow-x-auto pb-2 lg:max-h-[calc(100vh-13rem)] lg:flex-col lg:overflow-y-auto lg:overflow-x-visible lg:pb-0 lg:pr-1">
              {clips.map((clip) => (
                <ClipRow
                  key={clip.id}
                  jobId={job.id}
                  clip={clip}
                  selected={clip.id === selected.id}
                  onSelect={() => setSelectedId(clip.id)}
                />
              ))}
            </div>
          </nav>

          <div className="min-w-0">
            <ClipPlayer jobId={job.id} clip={selected} videoRef={videoRef} />
            <p className="tnum mt-3 text-center text-xs text-mute">
              {clock(selected.start_time)} to {clock(selected.end_time)} of the original
              {selected.crop_mode === "face" ? ", framed on the speaker" : selected.crop_mode === "center" ? ", center framed" : ""}
            </p>
          </div>

          <div className="min-w-0 lg:max-h-[calc(100vh-13rem)] lg:overflow-y-auto lg:pr-2">
            <ClipEditor
              key={selected.id}
              job={job}
              clip={selected}
              captionStyles={health?.caption_styles ?? FALLBACK_STYLES}
              trimLimit={health?.limits.trim_limit_seconds ?? 2}
              minClipSeconds={health?.limits.min_trim_clip_seconds ?? 5}
              onJobUpdate={onJobUpdate}
              onSeek={seek}
            />
          </div>
        </div>
      ) : (
        <p className="notice mt-6">This video has no clips. Start a new video to try again.</p>
      )}
    </section>
  );
}

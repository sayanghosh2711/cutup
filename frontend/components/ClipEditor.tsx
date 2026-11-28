"use client";

import { useEffect, useMemo, useState } from "react";
import { ApiError, clipDownloadUrl, updateClip } from "@/lib/api";
import { clockTenths, offsetLabel, secondsLabel } from "@/lib/format";
import type { ClipPatch, Clip, Job } from "@/lib/types";
import ScoreBadge from "./ScoreBadge";

interface Props {
  job: Job;
  clip: Clip;
  captionStyles: { id: string; label: string }[];
  trimLimit: number;
  minClipSeconds: number;
  onJobUpdate: (job: Job) => void;
  /** Seek the preview to a time in seconds from the start of the rendered clip. */
  onSeek: (seconds: number) => void;
}

interface Draft {
  start: number;
  end: number;
  style: string;
  /** Edited caption text by word index. Only words the person has touched appear here. */
  words: Record<number, string>;
}

const round2 = (n: number) => Math.round(n * 100) / 100;
const differs = (a: number, b: number) => Math.abs(a - b) > 0.005;

function draftFrom(clip: Clip): Draft {
  return { start: clip.start_time, end: clip.end_time, style: clip.caption_style, words: {} };
}

interface TrimProps {
  id: string;
  label: string;
  time: number;
  offset: number;
  min: number;
  max: number;
  limit: number;
  disabled: boolean;
  onChange: (offset: number) => void;
}

function TrimControl({ id, label, time, offset, min, max, limit, disabled, onChange }: TrimProps) {
  const set = (value: number) => onChange(Math.min(Math.max(Math.round(value * 10) / 10, min), max));
  return (
    <div>
      <div className="flex items-baseline justify-between gap-3">
        <label htmlFor={id} className="text-sm font-semibold">
          {label}
        </label>
        <span className="tnum text-sm">
          {clockTenths(time)} <span className="text-mute">({offsetLabel(offset)})</span>
        </span>
      </div>
      <div className="mt-2 flex items-center gap-2">
        <button
          type="button"
          className="btn-secondary tnum px-2.5 py-1.5 text-xs"
          disabled={disabled || offset <= min + 0.001}
          onClick={() => set(offset - 0.5)}
          aria-label={`Move ${label.toLowerCase()} half a second earlier`}
        >
          {"\u2212"}0.5s
        </button>
        <input
          id={id}
          type="range"
          className="trim-range"
          min={-limit}
          max={limit}
          step={0.1}
          value={offset}
          disabled={disabled}
          onChange={(e) => set(Number(e.target.value))}
          aria-valuetext={`${offsetLabel(offset)} from the original cut`}
        />
        <button
          type="button"
          className="btn-secondary tnum px-2.5 py-1.5 text-xs"
          disabled={disabled || offset >= max - 0.001}
          onClick={() => set(offset + 0.5)}
          aria-label={`Move ${label.toLowerCase()} half a second later`}
        >
          +0.5s
        </button>
      </div>
    </div>
  );
}

export default function ClipEditor({
  job,
  clip,
  captionStyles,
  trimLimit,
  minClipSeconds,
  onJobUpdate,
  onSeek,
}: Props) {
  const [draft, setDraft] = useState<Draft>(() => draftFrom(clip));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Start from the server's state whenever another clip is opened or a render lands.
  useEffect(() => {
    setDraft(draftFrom(clip));
    setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clip.id, clip.version]);

  const videoDuration = job.video?.duration ?? clip.original_end + trimLimit;
  const rendering = clip.status === "rendering";
  const locked = rendering || saving;

  const startOffset = round2(draft.start - clip.original_start);
  const endOffset = round2(draft.end - clip.original_end);
  // Each edge may move +/- trimLimit, must stay inside the video, and must leave a clip of minClipSeconds.
  const startMin = Math.max(-trimLimit, -clip.original_start);
  const startMax = Math.min(trimLimit, draft.end - minClipSeconds - clip.original_start);
  const endMin = Math.max(-trimLimit, draft.start + minClipSeconds - clip.original_end);
  const endMax = Math.min(trimLimit, videoDuration - clip.original_end);

  const editedWords = useMemo(
    () =>
      clip.words
        .filter((w) => draft.words[w.i] !== undefined && draft.words[w.i].trim() !== w.text)
        .map((w) => ({ i: w.i, text: draft.words[w.i].trim() })),
    [clip.words, draft.words],
  );

  const dirty =
    differs(draft.start, clip.start_time) ||
    differs(draft.end, clip.end_time) ||
    draft.style !== clip.caption_style ||
    editedWords.length > 0;

  const render = async () => {
    const patch: ClipPatch = {};
    if (differs(draft.start, clip.start_time)) patch.start_time = round2(draft.start);
    if (differs(draft.end, clip.end_time)) patch.end_time = round2(draft.end);
    if (draft.style !== clip.caption_style) patch.caption_style = draft.style;
    if (editedWords.length) patch.words = editedWords;
    setSaving(true);
    setError(null);
    try {
      onJobUpdate(await updateClip(job.id, clip.id, patch));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The clip couldn't be sent for rendering. Try again.");
    } finally {
      setSaving(false);
    }
  };

  const failedWithoutVideo = clip.status === "failed" && !clip.has_video;

  return (
    <div className="space-y-7">
      <header>
        <ScoreBadge score={clip.virality_score} size="lg" />
        <h2 className="mt-4 font-display text-2xl font-bold leading-tight tracking-tight">{clip.title}</h2>
        <p className="mt-3 border-l-2 border-cue pl-3 text-[15px] leading-relaxed">{clip.hook}</p>
      </header>

      <section aria-labelledby="why-heading">
        <h3 id="why-heading" className="text-sm font-semibold">
          Why this hook works
        </h3>
        <p className="mt-1.5 text-sm leading-relaxed text-mute">{clip.reason}</p>
      </section>

      {clip.error && (
        <p role="alert" className="rounded-md border border-hot/40 bg-hot/10 px-3.5 py-3 text-sm leading-relaxed">
          {clip.error}
        </p>
      )}

      <section aria-labelledby="trim-heading" className="space-y-4">
        <div className="flex items-baseline justify-between gap-3">
          <h3 id="trim-heading" className="text-sm font-semibold">
            Trim
          </h3>
          <p className="tnum text-sm text-mute">{secondsLabel(draft.end - draft.start)} long</p>
        </div>
        <TrimControl
          id={`trim-start-${clip.id}`}
          label="Start"
          time={draft.start}
          offset={startOffset}
          min={startMin}
          max={startMax}
          limit={trimLimit}
          disabled={locked}
          onChange={(offset) => setDraft((d) => ({ ...d, start: round2(clip.original_start + offset) }))}
        />
        <TrimControl
          id={`trim-end-${clip.id}`}
          label="End"
          time={draft.end}
          offset={endOffset}
          min={endMin}
          max={endMax}
          limit={trimLimit}
          disabled={locked}
          onChange={(offset) => setDraft((d) => ({ ...d, end: round2(clip.original_end + offset) }))}
        />
        <p className="text-xs leading-relaxed text-mute">
          Each edge can move up to {trimLimit} seconds from the original cut.
        </p>
      </section>

      <section role="radiogroup" aria-labelledby="editor-style-heading">
        <h3 id="editor-style-heading" className="mb-2 text-sm font-semibold">
          Caption style
        </h3>
        <div className="flex flex-wrap gap-2">
          {captionStyles.map((style) => {
            const selected = style.id === draft.style;
            return (
              <button
                key={style.id}
                type="button"
                role="radio"
                aria-checked={selected}
                disabled={locked}
                onClick={() => setDraft((d) => ({ ...d, style: style.id }))}
                className={`rounded-md border px-3 py-1.5 text-sm font-semibold transition-colors disabled:opacity-50 ${
                  selected ? "border-cue bg-cue/10 text-cue" : "border-line bg-slate text-paper hover:border-mute"
                }`}
              >
                {style.label}
              </button>
            );
          })}
        </div>
      </section>

      <section aria-labelledby="captions-heading">
        <h3 id="captions-heading" className="text-sm font-semibold">
          Captions
        </h3>
        <p className="mt-1.5 text-xs leading-relaxed text-mute">
          Click a word to jump the preview there. Retype it to fix it, or clear it to leave it out of the captions.
          Dimmed words are outside the trim.
        </p>
        <div className="mt-3 flex max-h-72 flex-wrap gap-x-0.5 gap-y-1.5 overflow-y-auto rounded-md border border-line bg-slate p-3">
          {clip.words.map((word, n) => {
            const text = draft.words[word.i] ?? word.text;
            const mid = (word.start + word.end) / 2;
            const inTrim = mid >= draft.start && mid <= draft.end;
            const changed = text.trim() !== word.text;
            return (
              <input
                key={word.i}
                type="text"
                value={text}
                maxLength={80}
                disabled={locked}
                spellCheck={false}
                autoComplete="off"
                placeholder={"\u2013"}
                aria-label={`Caption word ${n + 1}${inTrim ? "" : ", outside the trim"}`}
                style={{ width: `${Math.max(text.length, 1) + 1.2}ch` }}
                className={`rounded-sm border-b bg-transparent px-0.5 py-0.5 text-[15px] leading-tight outline-none transition-colors
                  focus:border-cue focus:bg-raised disabled:cursor-not-allowed ${
                    changed ? "border-cue/70 text-cue" : "border-transparent hover:border-line"
                  } ${inTrim ? "" : "opacity-35"}`}
                onFocus={() => {
                  const t = word.start - clip.start_time;
                  if (clip.has_video && t >= 0 && t <= clip.duration) onSeek(t);
                }}
                onChange={(e) => setDraft((d) => ({ ...d, words: { ...d.words, [word.i]: e.target.value } }))}
              />
            );
          })}
        </div>
      </section>

      {error && (
        <p role="alert" className="rounded-md border border-hot/40 bg-hot/10 px-3.5 py-3 text-sm leading-relaxed">
          {error}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2 border-t border-line pt-5">
        <button
          type="button"
          className="btn-primary"
          disabled={locked || (!dirty && !failedWithoutVideo)}
          onClick={render}
        >
          {rendering ? `Rendering ${Math.round(clip.progress)}%` : failedWithoutVideo && !dirty ? "Render again" : "Re-render clip"}
        </button>
        {clip.has_video && !rendering ? (
          <a className="btn-secondary" href={clipDownloadUrl(job.id, clip.id)} download>
            Download MP4
          </a>
        ) : (
          <span className="btn-secondary cursor-not-allowed opacity-45" aria-disabled="true">
            Download MP4
          </span>
        )}
        {dirty && !locked && (
          <button type="button" className="btn-quiet" onClick={() => setDraft(draftFrom(clip))}>
            Discard changes
          </button>
        )}
      </div>
      {dirty && !locked && (
        <p className="text-xs leading-relaxed text-mute">
          You have changes that aren&apos;t in the video yet. Re-render the clip to apply them.
        </p>
      )}
    </div>
  );
}

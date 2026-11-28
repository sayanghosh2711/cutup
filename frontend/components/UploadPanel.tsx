"use client";

import { useRef, useState, type DragEvent, type FormEvent } from "react";
import { ApiError, createJob } from "@/lib/api";
import { fileSizeLabel, isYouTubeVideoUrl } from "@/lib/format";
import type { Health, Job } from "@/lib/types";

const FALLBACK_LENGTHS = [30, 45, 60];
const FALLBACK_STYLES = [
  { id: "bold_yellow_pop", label: "Bold Yellow Pop" },
  { id: "clean_white", label: "Clean White" },
  { id: "minimal", label: "Minimal" },
];
const FALLBACK_EXTENSIONS = [".mp4", ".mov", ".m4v", ".mkv", ".webm"];

interface Props {
  health: Health | null;
  /** Set when the backend can't be reached or can't render (e.g. FFmpeg missing). */
  blocker: string | null;
  onCreated: (job: Job) => void;
}

/** A tiny still of each caption style, drawn in CSS to match the burned-in look. */
function StylePreview({ id }: { id: string }) {
  const outline = { textShadow: "0 0 1px #000, 1px 1px 0 #000, -1px 1px 0 #000, 1px -1px 0 #000, -1px -1px 0 #000, 0 2px 3px rgba(0,0,0,.6)" };
  return (
    <span aria-hidden="true" className="flex h-14 w-full items-end justify-center rounded bg-[#4a5368] pb-2">
      {id === "bold_yellow_pop" && (
        <span className="text-[12px] font-black uppercase leading-none tracking-tight text-white" style={outline}>
          this <span className="text-cue">part</span>
        </span>
      )}
      {id === "clean_white" && (
        <span className="text-[11px] font-bold leading-none text-white/55" style={{ textShadow: "0 1px 2px rgba(0,0,0,.8)" }}>
          this <span className="text-white">part</span> right
        </span>
      )}
      {id === "minimal" && (
        <span className="rounded-sm bg-black/55 px-1.5 py-0.5 text-[9px] leading-none text-white">this part right here</span>
      )}
    </span>
  );
}

export default function UploadPanel({ health, blocker, onCreated }: Props) {
  const lengths = health?.target_lengths ?? FALLBACK_LENGTHS;
  const styles = health?.caption_styles ?? FALLBACK_STYLES;
  const extensions = health?.limits.upload_extensions ?? FALLBACK_EXTENSIONS;
  const maxUploadMb = health?.limits.max_upload_mb ?? 2048;

  const [url, setUrl] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [targetLength, setTargetLength] = useState(45);
  const [captionStyle, setCaptionStyle] = useState("bold_yellow_pop");
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [uploaded, setUploaded] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const chooseFile = (candidate: File | undefined | null) => {
    if (!candidate) return;
    const ext = candidate.name.slice(candidate.name.lastIndexOf(".")).toLowerCase();
    if (!extensions.includes(ext)) {
      setError(`That file type isn't supported. Use ${extensions.map((e) => e.slice(1).toUpperCase()).join(", ")}.`);
      return;
    }
    if (candidate.size > maxUploadMb * 1024 * 1024) {
      setError(`That file is ${fileSizeLabel(candidate.size)}. The upload limit is ${maxUploadMb} MB.`);
      return;
    }
    setError(null);
    setFile(candidate);
    setUrl("");
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    if (!busy) chooseFile(event.dataTransfer.files?.[0]);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    if (!file && !isYouTubeVideoUrl(url)) {
      setError("That doesn't look like a YouTube video link. Paste a link to a single video, or upload a file instead.");
      return;
    }
    setError(null);
    setBusy(true);
    setUploaded(0);
    try {
      const job = await createJob(
        { file: file ?? undefined, youtubeUrl: file ? undefined : url.trim(), targetLength, captionStyle },
        setUploaded,
      );
      onCreated(job);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong while starting. Try again.");
      setBusy(false);
    }
  };

  const hasSource = !!file || url.trim().length > 0;
  const submitLabel = !busy
    ? "Find clips"
    : file && uploaded < 1
      ? `Uploading ${Math.round(uploaded * 100)}%`
      : "Starting";

  return (
    <form onSubmit={submit} className="rounded-xl border border-line bg-panel p-5 sm:p-6" noValidate>
      <fieldset disabled={busy} className="space-y-6">
        <div className="space-y-3">
          <label htmlFor="youtube-url" className="block text-sm font-semibold">
            YouTube link
          </label>
          <input
            id="youtube-url"
            type="url"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            placeholder="https://www.youtube.com/watch?v="
            className="field"
            value={url}
            disabled={!!file}
            onChange={(e) => {
              setUrl(e.target.value);
              setError(null);
            }}
          />

          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={onDrop}
            className={`rounded-md border border-dashed px-4 py-5 text-center transition-colors ${
              dragging ? "border-cue bg-cue/10" : "border-line bg-slate/60"
            }`}
          >
            <input
              ref={inputRef}
              type="file"
              className="sr-only"
              tabIndex={-1}
              accept={["video/mp4", "video/quicktime", "video/webm", ...extensions].join(",")}
              onChange={(e) => {
                chooseFile(e.target.files?.[0]);
                e.target.value = "";
              }}
            />
            {file ? (
              <div className="flex items-center justify-between gap-3 text-left">
                <div className="min-w-0">
                  <p className="truncate text-sm font-semibold">{file.name}</p>
                  <p className="tnum text-xs text-mute">{fileSizeLabel(file.size)}</p>
                </div>
                <button type="button" className="btn-quiet shrink-0" onClick={() => setFile(null)}>
                  Remove file
                </button>
              </div>
            ) : (
              <>
                <p className="text-sm text-mute">or drop a video file here</p>
                <button type="button" className="btn-secondary mt-3" onClick={() => inputRef.current?.click()}>
                  Choose a file
                </button>
                <p className="mt-3 text-xs text-mute">
                  {extensions.map((e) => e.slice(1).toUpperCase()).join(", ")} up to {maxUploadMb} MB
                </p>
              </>
            )}
          </div>
        </div>

        <div role="radiogroup" aria-labelledby="length-label">
          <p id="length-label" className="mb-2 text-sm font-semibold">
            Clip length
          </p>
          <div className="grid grid-cols-3 gap-2">
            {lengths.map((seconds) => {
              const selected = seconds === targetLength;
              return (
                <button
                  key={seconds}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  onClick={() => setTargetLength(seconds)}
                  className={`tnum rounded-md border px-3 py-2.5 text-sm font-semibold transition-colors ${
                    selected ? "border-cue bg-cue/10 text-cue" : "border-line bg-slate text-paper hover:border-mute"
                  }`}
                >
                  {seconds}s
                </button>
              );
            })}
          </div>
          <p className="mt-2 text-xs text-mute">
            Clips land near this length and always end on a finished sentence.
          </p>
        </div>

        <div role="radiogroup" aria-labelledby="style-label">
          <p id="style-label" className="mb-2 text-sm font-semibold">
            Caption style
          </p>
          <div className="grid grid-cols-3 gap-2">
            {styles.map((style) => {
              const selected = style.id === captionStyle;
              return (
                <button
                  key={style.id}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  onClick={() => setCaptionStyle(style.id)}
                  className={`rounded-md border p-1.5 text-left transition-colors ${
                    selected ? "border-cue bg-cue/10" : "border-line bg-slate hover:border-mute"
                  }`}
                >
                  <StylePreview id={style.id} />
                  <span className={`mt-1.5 block px-0.5 text-xs font-semibold ${selected ? "text-cue" : "text-paper"}`}>
                    {style.label}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      </fieldset>

      {(error || blocker) && (
        <p role="alert" className="mt-5 rounded-md border border-hot/40 bg-hot/10 px-3.5 py-3 text-sm leading-relaxed text-paper">
          {error ?? blocker}
        </p>
      )}

      <button type="submit" className="btn-primary mt-5 w-full py-3 text-base" disabled={busy || !hasSource || !!blocker}>
        {submitLabel}
      </button>
      {busy && file && (
        <div className="mt-3 h-1 overflow-hidden rounded-full bg-line" aria-hidden="true">
          <div className="h-full bg-cue transition-[width] duration-200" style={{ width: `${uploaded * 100}%` }} />
        </div>
      )}
    </form>
  );
}

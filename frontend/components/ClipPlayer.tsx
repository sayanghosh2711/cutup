"use client";

import type { RefObject } from "react";
import { clipThumbUrl, clipVideoUrl } from "@/lib/api";
import type { Clip } from "@/lib/types";

interface Props {
  jobId: string;
  clip: Clip;
  videoRef: RefObject<HTMLVideoElement | null>;
}

/** 9:16 preview of the rendered clip, captions burned in. */
export default function ClipPlayer({ jobId, clip, videoRef }: Props) {
  const rendering = clip.status === "rendering";
  return (
    <div
      className="relative mx-auto aspect-[9/16] overflow-hidden rounded-lg border border-line bg-black"
      style={{ height: "min(74vh, 720px)", maxWidth: "100%" }}
    >
      {clip.has_video ? (
        <video
          // A new key remounts the element so the browser loads the new render.
          key={`${clip.id}-${clip.version}`}
          ref={videoRef}
          src={clipVideoUrl(jobId, clip.id, clip.version)}
          poster={clip.has_thumbnail ? clipThumbUrl(jobId, clip.id, clip.version) : undefined}
          controls
          playsInline
          loop
          preload="metadata"
          className="h-full w-full object-contain"
          aria-label={`Preview of clip ${clip.rank}: ${clip.title}`}
        />
      ) : (
        <div className="flex h-full items-center justify-center px-6 text-center text-sm leading-relaxed text-mute">
          {clip.status === "failed"
            ? "This clip didn't render. Use Render again in the editor."
            : rendering
              ? null
              : "Waiting to render."}
        </div>
      )}

      {rendering && (
        <div
          className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-slate/85 px-8 text-center"
          role="status"
        >
          <p className="font-display text-xl font-bold">Rendering</p>
          <div className="h-1.5 w-full max-w-[12rem] overflow-hidden rounded-full bg-line">
            <div
              className="h-full bg-cue transition-[width] duration-300"
              style={{ width: `${Math.max(clip.progress, 3)}%` }}
            />
          </div>
          <p className="tnum text-sm text-mute">{Math.round(clip.progress)}%</p>
        </div>
      )}
    </div>
  );
}

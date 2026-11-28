"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, eventsUrl, getJob } from "./api";
import type { Job } from "./types";

const ACTIVE = new Set(["queued", "downloading", "transcribing", "scoring", "rendering"]);

export const isProcessing = (job: Job) => ACTIVE.has(job.status);

/**
 * Live job state.
 *
 * - While the pipeline runs, state arrives over Server-Sent Events. If the
 *   stream cannot be opened or drops, the hook falls back to polling.
 * - After the pipeline finishes, the hook polls only while a clip is being
 *   re-rendered.
 * - `accept` lets callers push a job they already have (e.g. a PATCH response);
 *   stale snapshots are ignored by comparing the server's revision counter.
 */
export function useJob(jobId: string | null) {
  const [job, setJob] = useState<Job | null>(null);
  const [missing, setMissing] = useState(false);
  const [offline, setOffline] = useState(false);

  const accept = useCallback((next: Job) => {
    setJob((prev) => (!prev || prev.id !== next.id || next.rev >= prev.rev ? next : prev));
  }, []);

  useEffect(() => {
    setJob(null);
    setMissing(false);
    setOffline(false);
    if (!jobId) return;

    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let source: EventSource | null = null;

    const poll = async () => {
      if (stopped) return;
      try {
        const next = await getJob(jobId);
        if (stopped) return;
        setOffline(false);
        accept(next);
        if (isProcessing(next)) timer = setTimeout(poll, 1200);
      } catch (err) {
        if (stopped) return;
        if (err instanceof ApiError && err.status === 404) {
          setMissing(true);
          return;
        }
        setOffline(true);
        timer = setTimeout(poll, 3000);
      }
    };

    if (typeof EventSource === "undefined") {
      void poll();
    } else {
      const es = new EventSource(eventsUrl(jobId));
      source = es;
      es.addEventListener("job", (event) => {
        try {
          setOffline(false);
          accept(JSON.parse((event as MessageEvent<string>).data) as Job);
        } catch {
          /* ignore a malformed frame; the next one replaces it */
        }
      });
      es.addEventListener("done", () => {
        es.close();
        source = null;
      });
      es.addEventListener("gone", () => {
        es.close();
        source = null;
        setMissing(true);
      });
      es.onerror = () => {
        if (source !== es) return; // already closed on purpose
        es.close();
        source = null;
        void poll();
      };
    }

    return () => {
      stopped = true;
      source?.close();
      source = null;
      if (timer) clearTimeout(timer);
    };
  }, [jobId, accept]);

  const rerendering = !!job && job.status === "completed" && job.clips.some((c) => c.status === "rendering");

  useEffect(() => {
    if (!jobId || !rerendering) return;
    let stopped = false;
    const interval = setInterval(async () => {
      try {
        const next = await getJob(jobId);
        if (!stopped) accept(next);
      } catch {
        /* transient; try again on the next tick */
      }
    }, 1000);
    return () => {
      stopped = true;
      clearInterval(interval);
    };
  }, [jobId, rerendering, accept]);

  return { job, missing, offline, accept };
}

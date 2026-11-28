"use client";

import { useCallback, useEffect, useState } from "react";
import ClipsDashboard from "@/components/ClipsDashboard";
import KaraokeHeadline from "@/components/KaraokeHeadline";
import ProcessingView from "@/components/ProcessingView";
import UploadPanel from "@/components/UploadPanel";
import { ApiError, deleteJob, getHealth, listJobs } from "@/lib/api";
import type { Health, Job, JobSummary } from "@/lib/types";
import { useJob } from "@/lib/useJob";

const STATUS_TEXT: Record<string, string> = {
  queued: "Waiting",
  downloading: "Processing",
  transcribing: "Processing",
  scoring: "Processing",
  rendering: "Processing",
  failed: "Stopped",
};

export default function Page() {
  const [jobId, setJobId] = useState<string | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [serverError, setServerError] = useState<string | null>(null);
  const [recent, setRecent] = useState<JobSummary[]>([]);
  const { job, missing, offline, accept } = useJob(jobId);

  const openJob = useCallback((id: string | null) => {
    setJobId(id);
    window.history.replaceState(null, "", id ? `?job=${id}` : window.location.pathname);
  }, []);

  // Deep link: /?job=<id> reopens a video after a refresh.
  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("job");
    if (id) setJobId(id);
  }, []);

  useEffect(() => {
    if (missing) openJob(null);
  }, [missing, openJob]);

  // Check the server and load recent videos whenever the home screen is shown.
  const refreshHome = useCallback(async () => {
    try {
      const [nextHealth, jobs] = await Promise.all([getHealth(), listJobs()]);
      setHealth(nextHealth);
      setRecent(jobs);
      setServerError(null);
    } catch (err) {
      setServerError(err instanceof ApiError ? err.message : "The processing server isn't responding.");
    }
  }, []);

  useEffect(() => {
    void refreshHome(); // also needed when a deep link opens straight into a video
  }, [refreshHome]);

  useEffect(() => {
    if (jobId) return;
    void refreshHome();
    const interval = setInterval(refreshHome, 8000);
    return () => clearInterval(interval);
  }, [jobId, refreshHome]);

  const removeJob = async (id: string) => {
    try {
      await deleteJob(id);
    } catch {
      /* already gone */
    }
    if (id === jobId) openJob(null);
    else void refreshHome();
  };

  const blocker = serverError ?? health?.ffmpeg.problem ?? null;

  return (
    <div className="flex min-h-full flex-col">
      <header className="flex items-center justify-between gap-4 border-b border-line px-5 py-3.5 sm:px-8">
        <button
          type="button"
          onClick={() => openJob(null)}
          className="font-display text-xl font-extrabold tracking-tight"
          aria-label="Cutdown home"
        >
          Cutdown
        </button>
        <p className="flex items-center gap-2 text-xs text-mute" role="status">
          <span
            aria-hidden="true"
            className={`h-2 w-2 rounded-full ${serverError ? "bg-hot" : health ? "bg-cool" : "bg-mute"}`}
          />
          {serverError ? "Server offline" : health ? "Server ready" : "Connecting"}
        </p>
      </header>

      <main className="flex-1">
        {!jobId && (
          <div className="mx-auto grid w-full max-w-6xl gap-10 px-5 py-10 sm:px-8 lg:grid-cols-[minmax(0,1.05fr)_minmax(0,0.95fr)] lg:gap-16 lg:py-16">
            <div>
              <KaraokeHeadline />
              <p className="mt-6 max-w-[34rem] text-lg leading-relaxed text-mute">
                Paste a YouTube link or upload a recording. Cutdown transcribes it, picks the moments most likely
                to hold attention, and renders each one as a vertical clip with word-by-word captions.
              </p>

              {health && !health.llm.configured && !serverError && (
                <p className="notice mt-8 max-w-[34rem]">
                  No LLM key is set, so clips will be ranked by the built-in scorer. Add a key to backend/.env and
                  restart the backend for better picks.
                </p>
              )}

              {recent.length > 0 && (
                <section className="mt-10 max-w-[34rem]" aria-labelledby="recent-heading">
                  <h2 id="recent-heading" className="text-sm font-semibold">
                    Recent videos
                  </h2>
                  <ul className="mt-3 divide-y divide-line border-y border-line">
                    {recent.slice(0, 6).map((item) => (
                      <li key={item.id} className="flex items-center gap-3 py-2.5">
                        <button
                          type="button"
                          onClick={() => openJob(item.id)}
                          className="min-w-0 flex-1 text-left hover:text-cue"
                        >
                          <span className="block truncate text-sm font-semibold">{item.title}</span>
                          <span className="tnum block text-xs text-mute">
                            {item.status === "completed"
                              ? `${item.clip_count} clip${item.clip_count === 1 ? "" : "s"}`
                              : STATUS_TEXT[item.status] ?? item.status}
                          </span>
                        </button>
                        <button
                          type="button"
                          className="btn-quiet px-2 py-1 text-xs"
                          onClick={() => {
                            if (window.confirm(`Delete "${item.title}" and its clips?`)) void removeJob(item.id);
                          }}
                        >
                          Delete
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
            </div>

            <UploadPanel health={health} blocker={blocker} onCreated={(created: Job) => openJob(created.id)} />
          </div>
        )}

        {jobId && !job && (
          <p className="px-5 py-20 text-center text-sm text-mute" role="status">
            {offline ? "Can't reach the processing server. Retrying." : "Loading the video."}
          </p>
        )}

        {jobId && job && job.status !== "completed" && (
          <ProcessingView
            job={job}
            offline={offline}
            onCancel={() => {
              if (window.confirm("Stop processing and delete this video?")) void removeJob(job.id);
            }}
            onStartOver={() => openJob(null)}
          />
        )}

        {jobId && job && job.status === "completed" && (
          <ClipsDashboard job={job} health={health} onJobUpdate={accept} onNewVideo={() => openJob(null)} />
        )}
      </main>
    </div>
  );
}

import type { ClipPatch, Health, Job, JobSummary, NewJobInput } from "./types";

export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

const UNREACHABLE = `Can't reach the processing server at ${API_URL}. Start the backend, then try again.`;

/** FastAPI sends {"detail": "..."} or, for validation errors, {"detail": [{msg}]}. */
function detailToMessage(body: unknown, status: number): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const parts = detail
        .map((d) => (d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : ""))
        .filter(Boolean);
      if (parts.length) return parts.join(" ");
    }
  }
  return `The server returned an error (${status}).`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { cache: "no-store", ...init });
  } catch {
    throw new ApiError(UNREACHABLE, 0);
  }
  if (!res.ok) {
    let body: unknown = null;
    try {
      body = await res.json();
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(detailToMessage(body, res.status), res.status);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const getHealth = () => request<Health>("/api/health");
export const listJobs = () => request<JobSummary[]>("/api/jobs");
export const getJob = (jobId: string) => request<Job>(`/api/jobs/${jobId}`);
export const deleteJob = (jobId: string) => request<void>(`/api/jobs/${jobId}`, { method: "DELETE" });

export const updateClip = (jobId: string, clipId: string, patch: ClipPatch) =>
  request<Job>(`/api/jobs/${jobId}/clips/${clipId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });

/** Starts a job. Uses XMLHttpRequest so large uploads can report progress. */
export function createJob(input: NewJobInput, onUploadProgress?: (fraction: number) => void): Promise<Job> {
  const form = new FormData();
  form.append("target_length", String(input.targetLength));
  form.append("caption_style", input.captionStyle);
  if (input.file) form.append("file", input.file, input.file.name);
  else form.append("youtube_url", input.youtubeUrl ?? "");

  return new Promise<Job>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_URL}/api/jobs`);
    xhr.responseType = "text";
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onUploadProgress) onUploadProgress(event.loaded / event.total);
    };
    xhr.onerror = () => reject(new ApiError(UNREACHABLE, 0));
    xhr.onabort = () => reject(new ApiError("The upload was cancelled.", 0));
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* non-JSON body */
      }
      if (xhr.status >= 200 && xhr.status < 300 && body) resolve(body as Job);
      else reject(new ApiError(detailToMessage(body, xhr.status), xhr.status));
    };
    xhr.send(form);
  });
}

export const eventsUrl = (jobId: string) => `${API_URL}/api/jobs/${jobId}/events`;
export const clipVideoUrl = (jobId: string, clipId: string, version: number) =>
  `${API_URL}/api/jobs/${jobId}/clips/${clipId}/video?v=${version}`;
export const clipThumbUrl = (jobId: string, clipId: string, version: number) =>
  `${API_URL}/api/jobs/${jobId}/clips/${clipId}/thumbnail?v=${version}`;
export const clipDownloadUrl = (jobId: string, clipId: string) =>
  `${API_URL}/api/jobs/${jobId}/clips/${clipId}/download`;
export const downloadAllUrl = (jobId: string) => `${API_URL}/api/jobs/${jobId}/download-all`;

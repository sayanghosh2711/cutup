/** 75 -> "1:15", 3725 -> "1:02:05" */
export function clock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/** 75.46 -> "1:15.5" (tenths, for trim handles) */
export function clockTenths(seconds: number): string {
  const tenths = Math.max(0, Math.round(seconds * 10));
  const whole = Math.floor(tenths / 10);
  return `${clock(whole)}.${tenths % 10}`;
}

/** 42.3 -> "42s" */
export function secondsLabel(seconds: number): string {
  return `${Math.round(seconds)}s`;
}

/** +0.5 -> "+0.5s", 0 -> "original" */
export function offsetLabel(delta: number): string {
  const rounded = Math.round(delta * 10) / 10;
  if (rounded === 0) return "original";
  return `${rounded > 0 ? "+" : "\u2212"}${Math.abs(rounded).toFixed(1)}s`;
}

export interface ScoreTone {
  label: string;
  text: string;
  bg: string;
  bar: string;
}

/** Colour and wording for a virality score. Matches the calibration in the scorer prompt. */
export function scoreTone(score: number): ScoreTone {
  if (score >= 85) return { label: "Standout", text: "text-hot", bg: "bg-hot/15", bar: "bg-hot" };
  if (score >= 70) return { label: "Strong", text: "text-cue", bg: "bg-cue/15", bar: "bg-cue" };
  if (score >= 55) return { label: "Solid", text: "text-cool", bg: "bg-cool/15", bar: "bg-cool" };
  return { label: "Filler", text: "text-mute", bg: "bg-mute/15", bar: "bg-mute" };
}

/** Client-side mirror of backend/downloader.py:extract_video_id. */
export function isYouTubeVideoUrl(raw: string): boolean {
  let value = raw.trim();
  if (!value) return false;
  if (!/^https?:\/\//i.test(value)) value = `https://${value}`;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  const host = url.hostname.toLowerCase();
  const id = /^[A-Za-z0-9_-]{11}$/;
  if (host === "youtu.be") return id.test(url.pathname.slice(1).split("/")[0] ?? "");
  if (["youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"].includes(host)) {
    if (url.pathname === "/watch") return id.test(url.searchParams.get("v") ?? "");
    const match = url.pathname.match(/^\/(shorts|live|embed|v)\/([^/?#]+)/);
    return !!match && id.test(match[2]);
  }
  return false;
}

export function fileSizeLabel(bytes: number): string {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
  return `${Math.max(1, Math.round(bytes / 1024 ** 2))} MB`;
}

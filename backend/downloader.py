"""YouTube URL validation and download via yt-dlp."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from errors import DownloadError, InvalidSourceError

_YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def extract_video_id(url: str) -> str | None:
    """Return the 11-character video id for any common YouTube URL shape, else None."""
    url = (url or "").strip()
    if not url:
        return None
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    candidate: str | None = None
    if host == "youtu.be":
        candidate = path.lstrip("/").split("/")[0]
    elif host in _YT_HOSTS:
        if path == "/watch":
            candidate = (parse_qs(parsed.query).get("v") or [""])[0]
        else:
            match = re.match(r"^/(shorts|live|embed|v)/([^/?#]+)", path)
            if match:
                candidate = match.group(2)
    return candidate if candidate and _ID_RE.match(candidate) else None


def canonical_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _clean(message: str) -> str:
    message = _ANSI_RE.sub("", str(message)).strip()
    message = re.sub(r"^ERROR:\s*", "", message)
    message = re.sub(r"^\[[^\]]+\]\s*[\w-]{11}:\s*", "", message)
    return message[:300]


def download_youtube(
    url: str,
    dest_dir: Path,
    on_progress: Callable[[float, str], None],
    max_minutes: int,
) -> dict:
    """Download ``url`` into ``dest_dir/source.mp4``. Returns {path, title, duration}."""
    video_id = extract_video_id(url)
    if not video_id:
        raise InvalidSourceError("That is not a YouTube video link. Paste a link to a single video.")
    url = canonical_url(video_id)

    try:
        import yt_dlp
        from yt_dlp.utils import DownloadError as YtDownloadError
    except ImportError as exc:  # pragma: no cover - install problem
        raise DownloadError("yt-dlp is not installed. Run: pip install -r requirements.txt") from exc

    base_opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 30}

    on_progress(0.0, "Looking up the video")
    try:
        with yt_dlp.YoutubeDL({**base_opts, "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except YtDownloadError as exc:
        raise DownloadError(f"YouTube would not serve this video: {_clean(exc)}") from exc
    except Exception as exc:  # network errors, extractor bugs
        raise DownloadError(f"Could not reach YouTube: {_clean(exc)}") from exc

    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise DownloadError("Live and upcoming streams cannot be clipped. Try again once the stream has ended.")
    duration = float(info.get("duration") or 0)
    if duration and duration > max_minutes * 60:
        raise DownloadError(
            f"This video is {duration / 60:.0f} minutes long. The limit is {max_minutes} minutes.",
            code="too_long",
        )

    best = {"frac": 0.0}

    def hook(d: dict) -> None:
        if d.get("status") != "downloading":
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        if total:
            # Video and audio arrive as two files; never let the bar run backwards.
            best["frac"] = max(best["frac"], min(d.get("downloaded_bytes", 0) / total, 1.0) * 0.95)
            on_progress(best["frac"], "Downloading from YouTube")

    opts = {
        **base_opts,
        "format": (
            "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/"
            "bv*[height<=1080]+ba/b[height<=1080]/b"
        ),
        "merge_output_format": "mp4",
        "outtmpl": str(dest_dir / "source.%(ext)s"),
        "noprogress": True,
        "retries": 3,
        "fragment_retries": 3,
        "progress_hooks": [hook],
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    except YtDownloadError as exc:
        raise DownloadError(f"The download failed: {_clean(exc)}") from exc
    except Exception as exc:
        raise DownloadError(f"The download failed: {_clean(exc)}") from exc

    files = [
        p for p in dest_dir.glob("source.*")
        if p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov", ".m4v"}
    ]
    if not files:
        raise DownloadError("The download finished but no video file was produced.")
    on_progress(1.0, "Download complete")
    return {
        "path": max(files, key=lambda p: p.stat().st_size),
        "title": (info.get("title") or "YouTube video")[:200],
        "duration": duration,
    }

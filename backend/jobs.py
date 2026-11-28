"""Thread-safe in-memory job store with JSON persistence on disk.

Each job lives in ``DATA_DIR/jobs/<job_id>/`` next to its media:

    job.json          persisted state (this module)
    source.mp4        downloaded / uploaded video
    transcript.json   word-level transcript
    clips/<clip>_v<n>.mp4 / .jpg / .ass

A job is a plain dict so it serialises without ceremony. Fields that must not
reach the browser (absolute paths) are removed by :func:`public_job`.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

log = logging.getLogger("cutdown.jobs")

ACTIVE_STATUSES = ("queued", "downloading", "transcribing", "scoring", "rendering")
TERMINAL_STATUSES = ("completed", "failed")


def _now() -> float:
    return round(time.time(), 3)


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class JobStore:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}

    # ------------------------------------------------------------ paths --
    def job_dir(self, job_id: str) -> Path:
        return self.root / job_id

    def clips_dir(self, job_id: str) -> Path:
        path = self.job_dir(job_id) / "clips"
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ------------------------------------------------------- persistence --
    def _persist(self, job: dict) -> None:
        path = self.job_dir(job["id"]) / "job.json"
        tmp = path.with_suffix(".json.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:  # disk full, AV lock... never crash the worker
            log.warning("could not persist job %s: %s", job["id"], exc)

    def recover(self) -> None:
        """Load jobs from disk at startup; anything mid-flight is marked failed."""
        with self._lock:
            for entry in sorted(self.root.iterdir()):
                state = entry / "job.json"
                if not state.is_file():
                    continue
                try:
                    job = json.loads(state.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    log.warning("skipping unreadable job file %s", state)
                    continue
                if job.get("status") in ACTIVE_STATUSES:
                    job["status"] = "failed"
                    job["error"] = {
                        "code": "interrupted",
                        "message": "The server restarted while this video was processing. Start it again.",
                    }
                for clip in job.get("clips", []):
                    if clip.get("status") in ("rendering", "queued"):
                        has_file = bool(clip.get("file")) and (entry / "clips" / clip["file"]).is_file()
                        clip["status"] = "ready" if has_file else "failed"
                        clip["error"] = None if has_file else "Rendering was interrupted. Re-render this clip."
                job["rev"] = int(job.get("rev", 0)) + 1
                self._jobs[job["id"]] = job
                self._persist(job)

    # -------------------------------------------------------------- CRUD --
    def create(self, source: dict, settings: dict, job_id: str | None = None) -> dict:
        job = {
            "id": job_id or new_id(),
            "status": "queued",
            "progress": 0.0,
            "step_progress": 0.0,
            "message": "Waiting to start",
            "error": None,
            "warnings": [],
            "source": source,
            "settings": settings,
            "video": None,
            "scorer": None,
            "clips": [],
            "created_at": _now(),
            "updated_at": _now(),
            "rev": 1,
        }
        with self._lock:
            self._jobs[job["id"]] = job
            self._persist(job)
            return copy.deepcopy(job)

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return copy.deepcopy(job) if job else None

    def list(self) -> list[dict]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j["created_at"], reverse=True)
            return copy.deepcopy(jobs)

    def mutate(self, job_id: str, fn: Callable[[dict], None], persist: bool = True) -> dict | None:
        """Apply ``fn`` to the live job under the lock. Returns None if deleted."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            fn(job)
            job["rev"] += 1
            job["updated_at"] = _now()
            if persist:
                self._persist(job)
            return copy.deepcopy(job)

    def update(self, job_id: str, persist: bool = True, **fields) -> dict | None:
        return self.mutate(job_id, lambda job: job.update(fields), persist=persist)

    def update_clip(self, job_id: str, clip_id: str, persist: bool = True, **fields) -> dict | None:
        def apply(job: dict) -> None:
            for clip in job["clips"]:
                if clip["id"] == clip_id:
                    clip.update(fields)
                    return

        return self.mutate(job_id, apply, persist=persist)

    def delete(self, job_id: str) -> bool:
        with self._lock:
            existed = self._jobs.pop(job_id, None) is not None
        # Files may still be open (a running ffmpeg, a browser download): best effort.
        shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
        return existed


def find_clip(job: dict, clip_id: str) -> dict | None:
    return next((c for c in job["clips"] if c["id"] == clip_id), None)


def public_job(job: dict) -> dict:
    """Copy of the job that is safe to send to the browser."""
    out = copy.deepcopy(job)
    out["source"].pop("path", None)
    for clip in out["clips"]:
        clip["has_video"] = bool(clip.pop("file", None))
        clip["has_thumbnail"] = bool(clip.pop("thumb", None))
    return out


def job_summary(job: dict) -> dict:
    video = job.get("video") or {}
    return {
        "id": job["id"],
        "status": job["status"],
        "title": video.get("title") or job["source"].get("label") or "Untitled video",
        "source_type": job["source"]["type"],
        "clip_count": sum(1 for c in job["clips"] if c.get("status") == "ready"),
        "created_at": job["created_at"],
    }

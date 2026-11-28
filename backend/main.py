"""Cutdown API: FastAPI endpoints, the background pipeline and job status.

Run:  uvicorn main:app --host 127.0.0.1 --port 8000

Endpoints
---------
GET    /api/health                                  environment + config status
POST   /api/jobs                                    start a job (YouTube URL or file upload)
GET    /api/jobs                                    recent jobs
GET    /api/jobs/{job}                              full job state (polling)
GET    /api/jobs/{job}/events                       live job state (Server-Sent Events)
DELETE /api/jobs/{job}                              cancel + delete a job and its files
PATCH  /api/jobs/{job}/clips/{clip}                 edit captions / trim / style, then re-render
GET    /api/jobs/{job}/clips/{clip}/video           inline MP4 (supports Range for seeking)
GET    /api/jobs/{job}/clips/{clip}/thumbnail       poster JPEG
GET    /api/jobs/{job}/clips/{clip}/download        MP4 as attachment
GET    /api/jobs/{job}/download-all                 ZIP of every finished clip
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

import config
import downloader
import transcriber
import video_processor as vp
import virality_scorer
from errors import FFmpegError, InvalidSourceError, JobCancelled, NoSpeechError, PipelineError
from jobs import TERMINAL_STATUSES, JobStore, find_clip, job_summary, new_id, public_job

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("cutdown.api")

store = JobStore(config.DATA_DIR / "jobs")
pipeline_pool = ThreadPoolExecutor(max_workers=config.JOB_CONCURRENCY, thread_name_prefix="pipeline")
render_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="rerender")

# Overall progress range (percent) covered by each pipeline stage.
STAGES = {
    "downloading": (0.0, 12.0),
    "transcribing": (12.0, 55.0),
    "scoring": (55.0, 62.0),
    "rendering": (62.0, 100.0),
}
_ID_RE = re.compile(r"^[0-9a-f]{12}$")


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.recover()
    status = vp.check_ffmpeg(refresh=True)
    if not status["ok"]:
        log.warning("FFmpeg check failed: %s", vp.ffmpeg_problem())
    yield
    pipeline_pool.shutdown(wait=False, cancel_futures=True)
    render_pool.shutdown(wait=False, cancel_futures=True)


app = FastAPI(title="Cutdown API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)


# =================================================================== helpers
def _job_or_404(job_id: str) -> dict:
    job = store.get(job_id) if _ID_RE.match(job_id) else None
    if job is None:
        raise HTTPException(404, "That job doesn't exist. It may have been deleted.")
    return job


def _clip_or_404(job: dict, clip_id: str) -> dict:
    clip = find_clip(job, clip_id) if _ID_RE.match(clip_id) else None
    if clip is None:
        raise HTTPException(404, "That clip doesn't exist.")
    return clip


def _slug(text: str, fallback: str = "clip") -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()[:60].strip("-")
    return slug or fallback


def _clip_filename(clip: dict) -> str:
    return f"{clip['rank']:02d}-{_slug(clip['title'])}-score{clip['virality_score']}.mp4"


def _stage(job_id: str, status: str, frac: float, message: str | None = None, persist: bool = False) -> None:
    """Report progress for a stage. Raises JobCancelled if the job was deleted."""
    lo, hi = STAGES[status]
    frac = min(max(frac, 0.0), 1.0)

    def apply(job: dict) -> None:
        job["status"] = status
        job["progress"] = round(lo + (hi - lo) * frac, 1)
        job["step_progress"] = round(frac * 100, 1)
        if message is not None:
            job["message"] = message

    if store.mutate(job_id, apply, persist=persist) is None:
        raise JobCancelled()


def _fail(job_id: str, code: str, message: str) -> None:
    log.warning("job %s failed [%s]: %s", job_id, code, message)
    store.update(job_id, status="failed", error={"code": code, "message": message}, message="Stopped")


def _caption_words(clip: dict) -> list[dict]:
    """Words that fall inside the clip's current trim, with clip-relative times."""
    start, end = clip["start_time"], clip["end_time"]
    out = []
    for w in clip["words"]:
        text = w["text"].strip()
        mid = (w["start"] + w["end"]) / 2
        if not text or not (start <= mid <= end):
            continue
        out.append(
            {"text": text, "start": max(w["start"] - start, 0.0), "end": min(w["end"], end) - start}
        )
    return out


def _transcript_slice(clip: dict) -> str:
    return " ".join(w["text"] for w in _caption_words(clip))


def _build_clip(candidate: dict, rank: int, words: list[dict], duration: float, style: str) -> dict:
    start, end = candidate["start_time"], candidate["end_time"]
    pad = config.TRIM_LIMIT_SECONDS
    window = [w for w in words if w["end"] > start - pad and w["start"] < end + pad]
    return {
        "id": new_id(),
        "rank": rank,
        "title": candidate["title"],
        "hook": candidate["hook"],
        "reason": candidate["reason"],
        "virality_score": candidate["virality_score"],
        "start_time": start,
        "end_time": end,
        "original_start": start,
        "original_end": end,
        "duration": round(end - start, 2),
        "transcript_slice": candidate["transcript_slice"],
        # Every word inside the widest possible trim, so trimming never needs the full transcript.
        "words": [
            {"i": i, "text": w["text"], "start": w["start"], "end": w["end"]} for i, w in enumerate(window)
        ],
        "caption_style": style,
        "status": "queued",
        "progress": 0.0,
        "error": None,
        "version": 0,
        "crop_mode": None,
        "file": None,
        "thumb": None,
    }


def _render(job_id: str, clip_id: str, on_progress) -> None:
    """Render one clip to a new versioned file and swap it in.

    Versioned names matter on Windows, where a file that the browser is still
    streaming cannot be overwritten.
    """
    job = store.get(job_id)
    if job is None:
        raise JobCancelled()
    clip = find_clip(job, clip_id)
    if clip is None:
        raise JobCancelled()
    clips_dir = store.clips_dir(job_id)
    version = clip["version"] + 1
    out_path = clips_dir / f"{clip_id}_v{version}.mp4"
    result = vp.render_clip(
        src=Path(job["source"]["path"]),
        out_path=out_path,
        start=clip["start_time"],
        end=clip["end_time"],
        words=_caption_words(clip),
        style_id=clip["caption_style"],
        video=job["video"],
        on_progress=on_progress,
    )
    thumb_path = clips_dir / f"{clip_id}_v{version}.jpg"
    has_thumb = vp.make_thumbnail(out_path, thumb_path, at=min(1.0, clip["duration"] / 2))
    old_files = [clip.get("file"), clip.get("thumb"), f"{clip_id}_v{clip['version']}.ass"]
    updated = store.update_clip(
        job_id, clip_id,
        file=out_path.name, thumb=thumb_path.name if has_thumb else None,
        version=version, status="ready", progress=100.0, error=None, crop_mode=result["crop_mode"],
    )
    if updated is None:
        raise JobCancelled()
    for name in old_files:
        if not name:
            continue
        try:
            (clips_dir / name).unlink(missing_ok=True)
        except OSError:
            pass  # still open in a browser tab (Windows locks it); removed with the job


# ================================================================== pipeline
def run_pipeline(job_id: str) -> None:
    try:
        _run_pipeline(job_id)
    except JobCancelled:
        log.info("job %s was cancelled", job_id)
        shutil.rmtree(store.job_dir(job_id), ignore_errors=True)  # files the worker was still holding
    except PipelineError as exc:
        _fail(job_id, exc.code, exc.message)
    except Exception as exc:  # never let a worker thread die silently
        log.exception("job %s crashed", job_id)
        _fail(job_id, "internal", f"Something unexpected went wrong: {exc.__class__.__name__}: {exc}"[:400])


def _run_pipeline(job_id: str) -> None:
    job = store.get(job_id)
    if job is None:
        raise JobCancelled()
    job_dir = store.job_dir(job_id)
    settings = job["settings"]

    problem = vp.ffmpeg_problem()
    if problem:
        raise FFmpegError(problem, code="ffmpeg_missing")

    # ---- 1. Download / import ------------------------------------------------
    if job["source"]["type"] == "youtube":
        _stage(job_id, "downloading", 0.0, "Connecting to YouTube", persist=True)
        result = downloader.download_youtube(
            job["source"]["url"], job_dir,
            lambda f, m: _stage(job_id, "downloading", f, m),
            config.MAX_VIDEO_MINUTES,
        )
        src, title = Path(result["path"]), result["title"]
    else:
        _stage(job_id, "downloading", 0.5, "Checking the uploaded file", persist=True)
        src, title = Path(job["source"]["path"]), job["source"]["label"]

    info = vp.probe(src)
    duration = info["duration"]
    if duration < config.MIN_CLIP_SECONDS:
        raise InvalidSourceError(
            f"This video is only {duration:.0f} seconds long. Clips need at least "
            f"{config.MIN_CLIP_SECONDS:.0f} seconds of footage.",
            code="too_short",
        )
    if duration > config.MAX_VIDEO_MINUTES * 60:
        raise InvalidSourceError(
            f"This video is {duration / 60:.0f} minutes long. The limit is {config.MAX_VIDEO_MINUTES} minutes.",
            code="too_long",
        )
    if not info["has_audio"]:
        raise NoSpeechError("This video has no audio track. Clips are picked from what people say.")

    video = {"title": title, "duration": round(duration, 2), "width": info["width"],
             "height": info["height"], "fps": info["fps"]}

    def set_source(j: dict) -> None:
        j["video"] = video
        j["source"]["path"] = str(src)

    if store.mutate(job_id, set_source) is None:
        raise JobCancelled()
    _stage(job_id, "downloading", 1.0, "Video ready")

    # ---- 2. Transcribe -------------------------------------------------------
    _stage(job_id, "transcribing", 0.0, "Extracting audio", persist=True)
    transcript = transcriber.transcribe(
        src, job_dir, duration, lambda f, m: _stage(job_id, "transcribing", f, m)
    )
    (job_dir / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False), encoding="utf-8")

    # ---- 3. Find viral hooks -------------------------------------------------
    _stage(job_id, "scoring", 0.0, "Looking for the strongest hooks", persist=True)
    candidates, meta = virality_scorer.find_viral_clips(
        transcript, settings["target_length"], duration, lambda f, m: _stage(job_id, "scoring", f, m)
    )
    if not candidates:
        raise PipelineError(
            "No passage in this video is long enough to stand alone as a clip "
            f"(at least {config.MIN_CLIP_SECONDS:.0f} seconds of continuous speech is needed).",
            code="no_clips",
        )
    clips = [
        _build_clip(c, rank, transcript["words"], duration, settings["caption_style"])
        for rank, c in enumerate(candidates, start=1)
    ]
    warnings = list(meta["warnings"])
    if config.FACE_TRACKING and not vp.face_tracking_available():
        warnings.append("Face tracking is unavailable (OpenCV 4.x not found), so clips use a center crop.")

    def set_clips(j: dict) -> None:
        j["clips"] = clips
        j["scorer"] = {"provider": meta["provider"], "model": meta["model"]}
        j["warnings"] = warnings

    if store.mutate(job_id, set_clips) is None:
        raise JobCancelled()

    # ---- 4. Render -----------------------------------------------------------
    total = len(clips)
    failures: list[str] = []
    for index, clip in enumerate(clips):
        label = f"Rendering clip {index + 1} of {total}"
        _stage(job_id, "rendering", index / total, label, persist=True)
        store.update_clip(job_id, clip["id"], status="rendering", progress=0.0)

        def on_progress(frac: float, _i=index, _id=clip["id"], _label=label) -> None:
            store.update_clip(job_id, _id, persist=False, progress=round(frac * 100, 1))
            _stage(job_id, "rendering", (_i + frac) / total, _label)

        try:
            _render(job_id, clip["id"], on_progress)
        except FFmpegError as exc:
            if exc.code == "ffmpeg_missing":
                raise
            failures.append(exc.message)
            if store.update_clip(job_id, clip["id"], status="failed", error=exc.message, progress=0.0) is None:
                raise JobCancelled()

    if len(failures) == total:
        raise FFmpegError(f"None of the {total} clips could be rendered. First error: {failures[0]}")

    def finish(j: dict) -> None:
        j["status"] = "completed"
        j["progress"] = 100.0
        j["step_progress"] = 100.0
        done = total - len(failures)
        j["message"] = f"{done} clip{'s' if done != 1 else ''} ready"
        if failures:
            j["warnings"].append(
                f"{len(failures)} clip{'s' if len(failures) != 1 else ''} failed to render. Open one to retry it."
            )

    store.mutate(job_id, finish)


def rerender_clip(job_id: str, clip_id: str) -> None:
    def on_progress(frac: float) -> None:
        if store.update_clip(job_id, clip_id, persist=False, progress=round(frac * 100, 1)) is None:
            raise JobCancelled()

    try:
        _render(job_id, clip_id, on_progress)
    except JobCancelled:
        return
    except Exception as exc:
        message = exc.message if isinstance(exc, PipelineError) else f"{exc.__class__.__name__}: {exc}"
        log.warning("re-render of %s/%s failed: %s", job_id, clip_id, message)
        job = store.get(job_id)
        clip = find_clip(job, clip_id) if job else None
        if clip is not None:
            # Keep serving the previous render if there is one.
            store.update_clip(
                job_id, clip_id,
                status="ready" if clip.get("file") else "failed",
                progress=0.0,
                error=f"Re-render failed, so the previous version is still shown. {message}"
                if clip.get("file") else message,
            )


# ==================================================================== routes
@app.get("/api/health")
def health() -> dict:
    ffmpeg = vp.check_ffmpeg()
    return {
        "ok": ffmpeg["ok"],
        "ffmpeg": {**ffmpeg, "problem": vp.ffmpeg_problem()},
        "llm": config.llm_status(),
        "transcriber": {
            "mode": config.TRANSCRIBER,
            "model": config.OPENAI_WHISPER_MODEL if config.TRANSCRIBER == "openai" else config.WHISPER_MODEL,
        },
        "face_tracking": config.FACE_TRACKING and vp.face_tracking_available(),
        "limits": {
            "max_upload_mb": config.MAX_UPLOAD_MB,
            "max_video_minutes": config.MAX_VIDEO_MINUTES,
            "min_clip_seconds": config.MIN_CLIP_SECONDS,
            "trim_limit_seconds": config.TRIM_LIMIT_SECONDS,
            "min_trim_clip_seconds": config.MIN_TRIM_CLIP_SECONDS,
            "upload_extensions": sorted(config.ALLOWED_UPLOAD_EXTENSIONS),
        },
        "target_lengths": list(config.TARGET_LENGTHS),
        "caption_styles": [{"id": s.id, "label": s.label} for s in vp.CAPTION_STYLES.values()],
    }


@app.post("/api/jobs", status_code=201)
async def create_job(
    youtube_url: str | None = Form(None),
    target_length: int = Form(45),
    caption_style: str = Form(vp.DEFAULT_STYLE),
    file: UploadFile | None = File(None),
) -> dict:
    youtube_url = (youtube_url or "").strip()
    has_file = file is not None and bool(file.filename)
    if target_length not in config.TARGET_LENGTHS:
        raise HTTPException(422, "Target length must be 30, 45 or 60 seconds.")
    if caption_style not in vp.CAPTION_STYLES:
        raise HTTPException(422, "Unknown caption style.")
    if has_file == bool(youtube_url):
        raise HTTPException(422, "Provide either a YouTube link or a video file, not both.")
    problem = vp.ffmpeg_problem()
    if problem:
        raise HTTPException(503, problem)

    settings = {"target_length": target_length, "caption_style": caption_style}

    if youtube_url:
        video_id = downloader.extract_video_id(youtube_url)
        if not video_id:
            raise HTTPException(
                422, "That doesn't look like a YouTube video link. Paste a link to a single video, not a playlist or channel."
            )
        job = store.create(
            {"type": "youtube", "url": downloader.canonical_url(video_id), "label": youtube_url[:200]}, settings
        )
    else:
        assert file is not None
        name = Path(file.filename or "video.mp4").name
        ext = Path(name).suffix.lower()
        if ext not in config.ALLOWED_UPLOAD_EXTENSIONS:
            allowed = ", ".join(sorted(e.lstrip(".").upper() for e in config.ALLOWED_UPLOAD_EXTENSIONS))
            raise HTTPException(415, f"Unsupported file type. Upload one of: {allowed}.")
        job_id = new_id()
        job_dir = store.job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        dest = job_dir / f"source{ext}"
        limit = config.MAX_UPLOAD_MB * 1024 * 1024
        written = 0
        try:
            with dest.open("wb") as out:
                while chunk := await file.read(1024 * 1024):
                    written += len(chunk)
                    if written > limit:
                        raise HTTPException(413, f"That file is larger than the {config.MAX_UPLOAD_MB} MB upload limit.")
                    await asyncio.to_thread(out.write, chunk)
            if written == 0:
                raise HTTPException(422, "That file is empty.")
        except BaseException:
            store.delete(job_id)  # removes the partial upload
            raise
        job = store.create(
            {"type": "upload", "path": str(dest), "label": Path(name).stem[:200] or "Uploaded video"},
            settings, job_id=job_id,
        )

    pipeline_pool.submit(run_pipeline, job["id"])
    return public_job(job)


@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    return [job_summary(j) for j in store.list()[:20]]


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    return public_job(_job_or_404(job_id))


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str, request: Request) -> StreamingResponse:
    _job_or_404(job_id)

    async def stream():
        last_rev, idle = -1, 0
        while True:
            if await request.is_disconnected():
                return
            job = store.get(job_id)
            if job is None:
                yield 'event: gone\ndata: {}\n\n'
                return
            if job["rev"] != last_rev:
                last_rev, idle = job["rev"], 0
                yield f"event: job\ndata: {json.dumps(public_job(job), ensure_ascii=False)}\n\n"
                rendering = any(c["status"] == "rendering" for c in job["clips"])
                if job["status"] in TERMINAL_STATUSES and not rendering:
                    yield "event: done\ndata: {}\n\n"
                    return
            else:
                idle += 1
                if idle % 30 == 0:  # ~15 s: keep proxies from closing the stream
                    yield ": keep-alive\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str) -> None:
    _job_or_404(job_id)
    store.delete(job_id)  # a running pipeline notices on its next progress tick and stops


class WordEdit(BaseModel):
    i: int = Field(ge=0)
    text: str = Field(max_length=80)


class ClipUpdate(BaseModel):
    start_time: float | None = None
    end_time: float | None = None
    caption_style: str | None = None
    title: str | None = Field(default=None, max_length=120)
    words: list[WordEdit] | None = None


@app.patch("/api/jobs/{job_id}/clips/{clip_id}")
def update_clip(job_id: str, clip_id: str, body: ClipUpdate) -> dict:
    job = _job_or_404(job_id)
    clip = _clip_or_404(job, clip_id)
    if job["status"] != "completed":
        raise HTTPException(409, "Wait until the video has finished processing before editing clips.")
    if clip["status"] == "rendering":
        raise HTTPException(409, "This clip is already rendering. Wait for it to finish.")
    if not job["source"].get("path") or not Path(job["source"]["path"]).is_file():
        raise HTTPException(410, "The source video for this job is no longer on disk, so it can't be re-rendered.")
    problem = vp.ffmpeg_problem()
    if problem:
        raise HTTPException(503, problem)

    limit = config.TRIM_LIMIT_SECONDS
    video_duration = job["video"]["duration"]
    start = clip["start_time"] if body.start_time is None else round(body.start_time, 2)
    end = clip["end_time"] if body.end_time is None else round(body.end_time, 2)
    if abs(start - clip["original_start"]) > limit + 0.011 or abs(end - clip["original_end"]) > limit + 0.011:
        raise HTTPException(422, f"Start and end can each move at most {limit:g} seconds from the original cut.")
    start = max(start, 0.0)
    end = min(end, video_duration)
    if end - start < config.MIN_TRIM_CLIP_SECONDS:
        raise HTTPException(422, f"A clip must be at least {config.MIN_TRIM_CLIP_SECONDS:g} seconds long.")
    if body.caption_style is not None and body.caption_style not in vp.CAPTION_STYLES:
        raise HTTPException(422, "Unknown caption style.")
    if body.title is not None and not body.title.strip():
        raise HTTPException(422, "The title can't be empty.")
    edits = {e.i: " ".join(e.text.split()) for e in body.words or []}
    if any(i >= len(clip["words"]) for i in edits):
        raise HTTPException(422, "A caption edit points at a word that doesn't exist in this clip.")

    def apply(j: dict) -> None:
        target = find_clip(j, clip_id)
        if target is None:
            return
        target["start_time"], target["end_time"] = start, end
        target["duration"] = round(end - start, 2)
        if body.caption_style is not None:
            target["caption_style"] = body.caption_style
        if body.title is not None:
            target["title"] = body.title.strip()
        for word in target["words"]:
            if word["i"] in edits:
                word["text"] = edits[word["i"]]
        target["transcript_slice"] = _transcript_slice(target)
        target["status"] = "rendering"
        target["progress"] = 0.0
        target["error"] = None

    updated = store.mutate(job_id, apply)
    if updated is None:
        raise HTTPException(404, "That job doesn't exist. It may have been deleted.")
    render_pool.submit(rerender_clip, job_id, clip_id)
    return public_job(updated)


def _clip_file(job_id: str, clip_id: str, key: str) -> tuple[dict, Path]:
    job = _job_or_404(job_id)
    clip = _clip_or_404(job, clip_id)
    name = clip.get(key)
    path = store.job_dir(job_id) / "clips" / name if name else None
    if path is None or not path.is_file():
        raise HTTPException(404, "This clip hasn't been rendered yet.")
    return clip, path


@app.get("/api/jobs/{job_id}/clips/{clip_id}/video")
def clip_video(job_id: str, clip_id: str) -> FileResponse:
    _, path = _clip_file(job_id, clip_id, "file")
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "no-store"})


@app.get("/api/jobs/{job_id}/clips/{clip_id}/thumbnail")
def clip_thumbnail(job_id: str, clip_id: str) -> FileResponse:
    _, path = _clip_file(job_id, clip_id, "thumb")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/jobs/{job_id}/clips/{clip_id}/download")
def clip_download(job_id: str, clip_id: str) -> FileResponse:
    clip, path = _clip_file(job_id, clip_id, "file")
    return FileResponse(path, media_type="video/mp4", filename=_clip_filename(clip))


@app.get("/api/jobs/{job_id}/download-all")
def download_all(job_id: str) -> FileResponse:
    job = _job_or_404(job_id)
    clips_dir = store.job_dir(job_id) / "clips"
    ready = [
        (c, clips_dir / c["file"]) for c in job["clips"] if c.get("file") and (clips_dir / c["file"]).is_file()
    ]
    if not ready:
        raise HTTPException(404, "There are no finished clips to download yet.")
    zip_path = store.job_dir(job_id) / f"all-{uuid.uuid4().hex[:8]}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as archive:  # MP4 is already compressed
        for clip, path in ready:
            archive.write(path, arcname=_clip_filename(clip))
    title = _slug((job.get("video") or {}).get("title") or "clips", "clips")
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"{title}-clips.zip",
        background=BackgroundTask(lambda: zip_path.unlink(missing_ok=True)),
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000)

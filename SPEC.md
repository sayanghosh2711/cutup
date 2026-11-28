# Cutdown: product and engineering spec

Cutdown turns one long video into several ranked, captioned 9:16 clips.
This file is the source of truth for behaviour. If code and spec disagree, fix
one of them in the same change.

## 1. Architecture

```
Browser (Next.js, :3000)
   |  POST /api/jobs (multipart)        GET /api/jobs/{id}/events (SSE)
   |  PATCH /api/jobs/{id}/clips/{id}   GET .../video | /download | /download-all
   v
FastAPI (:8000) -- main.py
   |-- JobStore (jobs.py)        in-memory dict + job.json per job, thread-safe
   |-- pipeline pool (1 worker)  run_pipeline(job_id)
   |     1 downloading   downloader.py        yt-dlp, or the uploaded file
   |     2 transcribing  transcriber.py       faster-whisper | OpenAI Whisper API
   |     3 scoring       virality_scorer.py   Anthropic | OpenAI | Gemini | heuristic
   |     4 rendering     video_processor.py   OpenCV crop plan + .ass + ffmpeg
   `-- re-render pool (2 workers) rerender_clip(job_id, clip_id)

backend/data/jobs/<job_id>/
   job.json  source.mp4  transcript.json  clips/<clip_id>_v<n>.mp4|.jpg|.ass
```

Design decisions

| Decision | Reason |
| --- | --- |
| In-process thread pools, no Redis/Celery | Single-user local tool. One command to run. The job store is the only seam to replace if this is ever hosted. |
| SSE for progress, polling as fallback | One-way stream is all that is needed; `EventSource` reconnect logic is replaced by polling so a dropped stream never strands the UI. |
| LLM and Whisper API called over raw HTTPS (`httpx`) | Three providers without three SDKs or their version drift. |
| LLM output is never trusted | Timestamps are snapped to sentence boundaries, durations clamped, `transcript_slice` rebuilt from real words. |
| Heuristic scorer as fallback | The app works with no API key and survives provider outages. The UI says when it was used. |
| One `.ass` Dialogue event per spoken word | Renders identically in every libass build and allows the per-word "pop"; `\k` karaoke tags cannot scale a word. |
| ffmpeg runs with `cwd` = clip folder, subtitle passed by bare file name | Removes all Windows path escaping (`C\:`) from the filter graph. |
| Versioned output files (`<clip>_v2.mp4`) | Windows cannot overwrite a file the browser is still streaming. |
| Crop holds, then cuts | The crop stays fixed while the face is within 9% of frame width of its anchor and cuts after ~1 s of sustained movement. No jitter, no drifting pan. |

## 2. Data contracts

Job (`GET /api/jobs/{id}`, SSE `job` event)

```
id, status, progress (0-100), step_progress (0-100), message,
error {code, message} | null, warnings [string],
source {type: "youtube"|"upload", url?, label},
settings {target_length: 30|45|60, caption_style},
video {title, duration, width, height, fps} | null,
scorer {provider, model} | null,
clips [Clip], created_at, updated_at, rev
```

`status`: `queued -> downloading -> transcribing -> scoring -> rendering -> completed | failed`.
`rev` increases on every change; clients ignore snapshots with a lower `rev`.

Clip

```
id, rank, title, hook, reason, virality_score (1-100),
start_time, end_time, original_start, original_end, duration,
transcript_slice, words [{i, text, start, end}], caption_style,
status: queued|rendering|ready|failed, progress, error, version,
crop_mode: face|center|full|null, has_video, has_thumbnail
```

`words` holds every transcript word between `original_start - 2 s` and
`original_end + 2 s` (absolute source times), so trims and caption edits need
no other data. Absolute file paths never leave the server.

LLM scorer output (per clip, before validation):
`title, hook, start_time, end_time, virality_score, reason, transcript_slice`.

Error codes: `invalid_source, too_short, too_long, download_failed, no_speech,
transcription_failed, no_clips, ffmpeg_missing, ffmpeg_failed, interrupted, internal`.

## 3. Acceptance criteria

### 3.1 Home / upload

- AC-1 The form accepts a YouTube link or one video file, never both. Choosing a file disables the link field.
- AC-2 Drag-and-drop and the file picker accept MP4, MOV, M4V, MKV, WEBM up to `MAX_UPLOAD_MB`. Other types and oversize files are rejected in the browser with the reason, and again on the server (415 / 413).
- AC-3 Clip length offers 30s, 45s, 60s (default 45s). Caption style offers Bold Yellow Pop (default), Clean White, Minimal, each with a visual preview.
- AC-4 "Find clips" is disabled until a source is present and while a request is in flight. File uploads show percentage progress.
- AC-5 If the backend is unreachable or FFmpeg is unusable, the form says so, says how to fix it, and cannot be submitted.
- AC-6 Recent videos are listed and can be reopened or deleted. `/?job=<id>` reopens a video after refresh.

### 3.2 Processing view

- AC-7 Four ordered steps are shown: Downloading (Importing for uploads), Transcribing, Finding viral hooks, Rendering 9:16 clips. The active step fills with live progress; finished steps stay filled.
- AC-8 Overall percentage and a plain-language status line update at least once per second during transcription and rendering.
- AC-9 Progress never requires a page refresh: SSE first, automatic polling if the stream fails.
- AC-10 Cancel deletes the job and its files; the worker stops at its next progress tick and kills any running ffmpeg.
- AC-11 A failed job shows what happened and what to do next. It never shows a stack trace.

### 3.3 Clip selection

- AC-12 Clip count is `round(duration / (1.5 x target))`, at least 1, at most `MAX_CLIPS`.
- AC-13 Allowed clip duration per target: 30s -> 20-38 s, 45s -> 30-56 s, 60s -> 40-75 s. A clip may be shorter than the window only when the video has no more speech to add; it is never shorter than 15 s.
- AC-14 Every clip starts at the beginning of a sentence and ends at the end of one.
- AC-15 Clips overlapping a higher-scored clip by more than 40% of the shorter one are dropped.
- AC-16 `virality_score` is an integer from 1 to 100. Clips are ranked highest first.

### 3.4 Rendering

- AC-17 Output is 1080x1920, H.264 (yuv420p, High), AAC 48 kHz stereo, `+faststart`.
- AC-18 16:9 sources are cropped to 9:16 around the main face when one is found, otherwise around the center. Sources that are already 9:16 are scaled only.
- AC-19 Captions are burned in and timed per word. Bold Yellow Pop: uppercase, at most 3 words per line, spoken word turns yellow and pops. Clean White: at most 4 words, spoken word at full opacity, others dimmed. Minimal: at most 6 words on a translucent box, no per-word highlight.
- AC-20 One clip failing does not fail the job. The clip is marked failed with the FFmpeg message, the others still render, and the dashboard carries a warning.

### 3.5 Clips dashboard

- AC-21 Clips are listed best first with thumbnail, rank, title, duration, source timestamp and a colour-coded score (85+ hot, 70-84 yellow, 55-69 teal, below grey).
- AC-22 Selecting a clip shows a 9:16 player with native controls and seeking (HTTP Range), the hook, and "Why this hook works".
- AC-23 Trim: start and end each move at most 2.0 s from the original cut in 0.1 s steps (buttons move 0.5 s), stay inside the video, and keep the clip at least 5 s long. The server enforces the same limits (422).
- AC-24 Caption editor: every word in the trim window is editable. Retyping changes the caption text and keeps the original timing. Clearing a word removes it from the captions. Focusing a word seeks the preview to it. Words outside the trim are dimmed.
- AC-25 Caption style can be changed per clip.
- AC-26 "Re-render clip" is enabled only when something changed (or the clip has no video). It re-renders that clip only, shows progress on the player and list, and swaps in the new video when done. Edits to other clips are unaffected.
- AC-27 If a re-render fails, the previous video stays playable and the error is shown on the clip.
- AC-28 "Download MP4" downloads the current render as `<rank>-<title-slug>-score<N>.mp4`. "Download all (ZIP)" downloads every rendered clip.

## 4. Edge cases

| # | Case | Required behaviour |
| --- | --- | --- |
| E-1 | Not a YouTube video link (playlist, channel, other site, garbage) | Rejected in the browser and by `POST /api/jobs` with 422. No job is created. |
| E-2 | Private, deleted, age-gated or region-locked video | Job fails with `download_failed` and YouTube's reason. UI suggests uploading the file instead. |
| E-3 | Live or upcoming stream | `download_failed`: cannot be clipped until it has ended. |
| E-4 | Video longer than `MAX_VIDEO_MINUTES` | `too_long`, checked before download for YouTube and after probing for uploads. |
| E-5 | Video shorter than 15 s | `too_short`. |
| E-6 | Upload is not a video, is corrupt, or has no video track | `invalid_source` with advice to export as MP4. |
| E-7 | No audio track | `no_speech` before transcription starts. |
| E-8 | Silent or music-only audio (fewer than 25 words transcribed) | `no_speech`, stating how many words were heard. |
| E-9 | Speech exists but no 15 s passage of continuous speech | `no_clips`. |
| E-10 | Video shorter than the target length (e.g. 25 s video, 60s target) | One clip covering the available speech, if it is at least 15 s. |
| E-11 | LLM returns prose, code fences, string timestamps (`"1:02"`), scores out of range, times past the end, overlapping clips, or clips under 15 s | Parsed leniently, snapped, clamped, deduplicated, or dropped. Never crashes the job. |
| E-12 | LLM key missing, invalid, rate limited, model id unknown, or network down | Up to 3 attempts for retryable errors, then the heuristic scorer runs and the job carries a warning naming the cause. |
| E-13 | Transcript longer than one prompt | Split into overlapping chunks of about 45k characters; candidates are merged and deduplicated. |
| E-14 | FFmpeg missing, or built without libass / libx264 | `/api/health` reports it, the form is blocked, `POST /api/jobs` returns 503 with the install command. |
| E-15 | FFmpeg exits non-zero for one clip | Clip `failed` with the last 500 characters of stderr. Partial output is deleted. Job continues (AC-20). |
| E-16 | Every clip fails | Job `ffmpeg_failed` with the first error. |
| E-17 | Rotated phone footage (rotation metadata) | Displayed dimensions are used for crop planning. |
| E-18 | Portrait or square source | Portrait 9:16 is scaled; anything narrower than 9:16 keeps full width and trims top and bottom; square is center/face cropped. |
| E-19 | No face found, or OpenCV unavailable | Center crop. The job carries a warning when OpenCV itself is unavailable. |
| E-20 | Caption text containing `{`, `}`, `\` or line breaks | Neutralised so it cannot inject ASS override tags. |
| E-21 | All words cleared in a clip | Clip renders without captions. |
| E-22 | Trim request beyond 2 s, outside the video, or under 5 s | 422 with the rule that was broken. Nothing changes. |
| E-23 | PATCH while the clip is already rendering, or before the job completes | 409. |
| E-24 | Server restarts mid-job | On startup, active jobs become `failed` (`interrupted`); clips mid-render fall back to their previous file or `failed`. Completed jobs survive restarts. |
| E-25 | Job deleted while the browser is watching it | SSE sends `gone`; the UI returns to the home screen. |
| E-26 | Path traversal in ids | Job and clip ids must match `^[0-9a-f]{12}$`, otherwise 404. |
| E-27 | Two videos submitted at once | The second is `queued` and the UI says it is waiting. |

## 5. Out of scope for the MVP

Accounts and auth, cloud storage, B-roll and emoji, multi-speaker split-screen
layouts, aspect ratios other than 9:16, direct publishing to social platforms,
translation, dragging words to retime them.

## 6. Verification

Backend, no network or API key needed:

1. `python -m compileall backend` passes.
2. `GET /api/health` returns `ok: true`.
3. Upload a 1-3 minute talking-head MP4 with `LLM_PROVIDER=heuristic`. Expect `completed`, at least one clip, each 1080x1920 (`ffprobe`).
4. PATCH a clip with `start_time = original_start + 2.5`. Expect 422.
5. PATCH with a caption edit. Expect `rendering`, then `ready` with `version` + 1.
6. Upload a video with no audio track. Expect `failed` / `no_speech`.

Frontend: `npm run typecheck` and `npm run build` pass; walk AC-1 to AC-28 in a browser.

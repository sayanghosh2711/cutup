# Cutdown

Turn a long video into ranked, captioned 9:16 clips. Paste a YouTube link or
upload a file; Cutdown transcribes it with word-level timestamps, asks an LLM
for the strongest 30-60 second moments, crops each one to vertical around the
speaker, burns in word-by-word captions, and lets you trim, fix captions,
re-render and download.

- Behaviour, acceptance criteria and edge cases: [SPEC.md](SPEC.md)
- Agent roles for continued development: [.agents/](.agents)

## Project layout

```
cutdown/
├── SPEC.md                     acceptance criteria, data contracts, edge cases
├── README.md
├── .agents/
│   ├── builder.md              implements against SPEC.md
│   ├── product-reviewer.md     reviews from the creator's point of view
│   └── qa-agent.md             end-to-end and edge-case testing
├── scripts/
│   ├── check-ffmpeg.ps1        verifies ffmpeg, ffprobe, libass, libx264
│   ├── setup.ps1               one-time install for both apps
│   └── dev.ps1                 starts both servers
├── backend/
│   ├── requirements.txt
│   ├── .env.example
│   ├── main.py                 FastAPI routes, pipeline, SSE progress, re-render, downloads
│   ├── config.py               settings and product limits
│   ├── jobs.py                 thread-safe job store with JSON persistence
│   ├── errors.py               user-facing error types and codes
│   ├── downloader.py           YouTube URL validation + yt-dlp
│   ├── transcriber.py          faster-whisper or OpenAI Whisper API
│   ├── virality_scorer.py      LLM prompt, output validation, heuristic fallback
│   └── video_processor.py      face-aware crop plan, .ass captions, ffmpeg render
└── frontend/
    ├── package.json, tsconfig.json, next.config.mjs
    ├── tailwind.config.ts, postcss.config.mjs
    ├── .env.local.example
    ├── app/
    │   ├── layout.tsx, globals.css
    │   └── page.tsx            home, processing and dashboard screens
    ├── components/
    │   ├── KaraokeHeadline.tsx
    │   ├── UploadPanel.tsx     link / drag-and-drop, clip length, caption style
    │   ├── ProcessingView.tsx  four-step live progress, failure states
    │   ├── ClipsDashboard.tsx  ranked list, layout, download all
    │   ├── ClipPlayer.tsx      9:16 preview
    │   ├── ClipEditor.tsx      trim, caption words, style, re-render, download
    │   └── ScoreBadge.tsx
    └── lib/
        ├── api.ts, types.ts, format.ts
        └── useJob.ts           SSE with polling fallback
```

## Setup on Windows (PowerShell)

### 1. Install the tools (once)

```powershell
winget install --id Python.Python.3.12 -e
winget install --id OpenJS.NodeJS.LTS -e
winget install --id Gyan.FFmpeg -e
winget install --id DenoLand.Deno -e      # JavaScript runtime that recent yt-dlp versions use for YouTube
```

Close PowerShell and open a new window so PATH is refreshed, then check FFmpeg:

```powershell
ffmpeg -version
ffprobe -version
ffmpeg -hide_banner -filters | Select-String " ass "
ffmpeg -hide_banner -encoders | Select-String "libx264"
```

All four commands must print something. From the project root you can run the
same checks with `.\scripts\check-ffmpeg.ps1`.

If PowerShell refuses to run scripts, allow them for this window only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

### 2. Backend

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env                               # add an API key (optional, see below)
uvicorn main:app --host 127.0.0.1 --port 8000
```

Check it: open <http://127.0.0.1:8000/api/health>. `"ok": true` means FFmpeg
was found and is usable.

### 3. Frontend (second PowerShell window)

```powershell
cd frontend
npm install
Copy-Item .env.local.example .env.local
npm run dev
```

Open <http://localhost:3000>.

### Shortcut

```powershell
.\scripts\setup.ps1     # steps 2 and 3, install only
.\scripts\dev.ps1       # starts both servers in separate windows
```

## Configuration (`backend/.env`)

| Setting | Default | Meaning |
| --- | --- | --- |
| `LLM_PROVIDER` | `anthropic` | `anthropic`, `openai`, `gemini` or `heuristic` (no LLM) |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` | empty / `claude-sonnet-5-5` | Anthropic scorer |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | empty / `gpt-4.1-mini` | OpenAI scorer; set the model to one your key can use |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | empty / `gemini-2.5-flash` | Gemini scorer; set the model to one your key can use |
| `MAX_CLIPS` | `8` | Upper bound on clips per video |
| `TRANSCRIBER` | `local` | `local` (faster-whisper) or `openai` (Whisper API) |
| `WHISPER_MODEL` | `small` | `tiny` is fastest, `large-v3` most accurate |
| `WHISPER_DEVICE` / `WHISPER_COMPUTE_TYPE` | `cpu` / `int8` | Use `cuda` / `float16` with an NVIDIA GPU |
| `WHISPER_LANGUAGE` | empty | Force a language code, or leave empty to detect |
| `FACE_TRACKING` | `true` | `false` forces a center crop |
| `FFMPEG_PRESET` / `FFMPEG_CRF` | `veryfast` / `20` | x264 speed and quality |
| `FFMPEG_PATH` / `FFPROBE_PATH` | empty | Full paths if the tools are not on PATH |
| `MAX_UPLOAD_MB` / `MAX_VIDEO_MINUTES` | `2048` / `180` | Input limits |
| `JOB_CONCURRENCY` | `1` | Videos processed at once |
| `DATA_DIR` | `backend/data` | Where jobs, sources and clips are stored |
| `CORS_ORIGINS` | localhost:3000 | Origins allowed to call the API |

With no API key the app still works: clips are ranked by a built-in heuristic
scorer and the UI says so. Restart the backend after editing `.env`.

## How it works

1. **Download / import.** yt-dlp fetches up to 1080p MP4, or the upload is saved. ffprobe validates it.
2. **Transcribe.** Audio is extracted to 16 kHz mono and transcribed with word timestamps. Fewer than 25 words counts as "no speech".
3. **Find hooks.** The transcript is split into sentences with timestamps and sent to the LLM, which returns `title, hook, start_time, end_time, virality_score, reason, transcript_slice` as JSON. Every item is validated, snapped to sentence boundaries, forced into the length window, deduplicated and ranked.
4. **Render.** For each clip, OpenCV samples frames to find the main face and plans a crop that holds still and cuts only when the speaker moves; an `.ass` file with one event per spoken word produces the karaoke effect; one ffmpeg command crops, scales to 1080x1920, burns the captions and encodes H.264/AAC.
5. **Edit.** Trimming (±2 s per edge), caption word edits and style changes re-render only that clip.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| "FFmpeg was not found" in the UI | Install it, open a **new** terminal, restart the backend. Or set `FFMPEG_PATH` and `FFPROBE_PATH` in `.env`. |
| YouTube download fails | Update yt-dlp: `pip install -U "yt-dlp[default]"`. Make sure Deno is installed. Private, age-gated and region-locked videos cannot be fetched; upload the file instead. |
| First transcription is slow to start | faster-whisper downloads the model from Hugging Face on first use (a few hundred MB for `small`). |
| Transcription is slow | Use `WHISPER_MODEL=tiny` or `base`, use a GPU (`WHISPER_DEVICE=cuda`, `WHISPER_COMPUTE_TYPE=float16`), or set `TRANSCRIBER=openai`. |
| "LLM scoring failed" warning on the dashboard | The message names the cause (bad key, unknown model id, rate limit). Fix `.env` and restart; the clips shown were ranked by the built-in scorer. |
| Captions use a plain font | Bold Yellow Pop uses Arial Black and the others Arial, both standard on Windows. On other systems install them or change `font=` in `CAPTION_STYLES` in `video_processor.py`. |
| Clips are always center cropped | No face was detected (profile shots, wide shots), or `opencv-python-headless` 4.x is not installed. |
| `Activate.ps1 cannot be loaded` | `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` |
| Port already in use | Backend: `--port 8001` and set `NEXT_PUBLIC_API_URL` in `frontend/.env.local`. Frontend: `npx next dev -p 3001` and add that origin to `CORS_ORIGINS`. |

## Notes

- Only clip videos you own or have permission to reuse.
- Everything is stored locally under `backend/data/`. Deleting a video in the UI removes its files.
- This is a single-user local tool: there is no authentication. Do not expose port 8000 to a network.

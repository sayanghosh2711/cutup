"""Environment-driven settings. Import this module, never os.environ directly."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _str(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_str(name) or default)
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = _str(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


# --- LLM scorer ---
LLM_PROVIDER = _str("LLM_PROVIDER", "anthropic").lower()
ANTHROPIC_API_KEY = _str("ANTHROPIC_API_KEY")
ANTHROPIC_MODEL = _str("ANTHROPIC_MODEL", "claude-sonnet-5-5")
OPENAI_API_KEY = _str("OPENAI_API_KEY")
OPENAI_MODEL = _str("OPENAI_MODEL", "gpt-4.1-mini")
GEMINI_API_KEY = _str("GEMINI_API_KEY")
GEMINI_MODEL = _str("GEMINI_MODEL", "gemini-2.5-flash")
MAX_CLIPS = max(1, min(_int("MAX_CLIPS", 8), 20))

# --- Transcription ---
TRANSCRIBER = _str("TRANSCRIBER", "local").lower()
WHISPER_MODEL = _str("WHISPER_MODEL", "small")
WHISPER_DEVICE = _str("WHISPER_DEVICE", "cpu").lower()
WHISPER_COMPUTE_TYPE = _str("WHISPER_COMPUTE_TYPE", "int8")
WHISPER_LANGUAGE = _str("WHISPER_LANGUAGE") or None
OPENAI_WHISPER_MODEL = _str("OPENAI_WHISPER_MODEL", "whisper-1")

# --- Rendering ---
FACE_TRACKING = _bool("FACE_TRACKING", True)
FFMPEG_PRESET = _str("FFMPEG_PRESET", "veryfast")
FFMPEG_CRF = max(0, min(_int("FFMPEG_CRF", 20), 51))
FFMPEG_PATH = _str("FFMPEG_PATH", "ffmpeg")
FFPROBE_PATH = _str("FFPROBE_PATH", "ffprobe")

# --- Limits & server ---
MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 2048)
MAX_VIDEO_MINUTES = _int("MAX_VIDEO_MINUTES", 180)
JOB_CONCURRENCY = max(1, _int("JOB_CONCURRENCY", 1))
DATA_DIR = Path(_str("DATA_DIR") or (BASE_DIR / "data")).resolve()
CORS_ORIGINS = [
    o.strip()
    for o in _str("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
    if o.strip()
]

# --- Product rules (see SPEC.md) ---
TARGET_LENGTHS = (30, 45, 60)
MIN_CLIP_SECONDS = 15.0      # the scorer never returns a clip shorter than this
MIN_TRIM_CLIP_SECONDS = 5.0  # a manual trim may not shrink a clip below this
TRIM_LIMIT_SECONDS = 2.0     # each edge may move at most this far from the original
MIN_SPEECH_WORDS = 25        # fewer transcribed words than this == "no speech"
ALLOWED_UPLOAD_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}


def llm_status() -> dict:
    """Which scorer will actually run, for /api/health and job warnings."""
    keys = {
        "anthropic": (ANTHROPIC_API_KEY, ANTHROPIC_MODEL),
        "openai": (OPENAI_API_KEY, OPENAI_MODEL),
        "gemini": (GEMINI_API_KEY, GEMINI_MODEL),
    }
    if LLM_PROVIDER in keys:
        key, model = keys[LLM_PROVIDER]
        return {"provider": LLM_PROVIDER, "model": model, "configured": bool(key)}
    return {"provider": "heuristic", "model": None, "configured": LLM_PROVIDER == "heuristic"}

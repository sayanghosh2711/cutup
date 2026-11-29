"""Speech-to-text with word-level timestamps.

Two interchangeable engines, selected with TRANSCRIBER in .env:

* ``local``  - faster-whisper running on this machine (default, no key).
* ``openai`` - OpenAI Whisper API (audio is split into 10-minute MP3 chunks to
  stay under the 25 MB upload limit; timestamps are re-offset per chunk).

Both return the same transcript shape::

    {
      "language": "en",
      "duration": 1234.5,
      "words":    [{"text": "Hello", "start": 0.42, "end": 0.71}, ...],
      "segments": [{"start": 0.42, "end": 4.9, "text": "Hello and welcome."}, ...]
    }
"""
from __future__ import annotations

import logging
import threading
import wave
from pathlib import Path
from typing import Callable

import config
import video_processor as vp
from errors import FFmpegError, JobCancelled, NoSpeechError, TranscriptionError

log = logging.getLogger("cutdown.transcriber")

Progress = Callable[[float, str], None]

_model = None
_model_lock = threading.Lock()


# --------------------------------------------------------------- audio --
def extract_audio(src: Path, dest: Path) -> Path:
    """Decode the first audio stream to 16 kHz mono WAV (what Whisper expects)."""
    try:
        vp.run_ffmpeg(
            ["-i", str(src), "-vn", "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dest)]
        )
    except FFmpegError as exc:
        raise TranscriptionError(f"Could not read the audio track: {exc.message}") from exc
    if not dest.is_file() or dest.stat().st_size < 2048:
        raise NoSpeechError("This video's audio track is empty, so there is nothing to transcribe.")
    return dest


# ------------------------------------------------------- local whisper --
def load_wav(path: Path):
    """Read the 16 kHz mono 16-bit WAV written by extract_audio into float32 samples.

    Passing samples straight to faster-whisper means its own audio decoder
    (PyAV) is never used, so a PyAV version mismatch cannot break transcription.
    """
    import numpy as np

    try:
        with wave.open(str(path), "rb") as wav:
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getframerate() != 16000:
                raise TranscriptionError("The extracted audio is not 16 kHz mono 16-bit, so it can't be transcribed.")
            frames = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError, OSError) as exc:
        raise TranscriptionError(f"Could not read the extracted audio: {exc}") from exc
    samples = np.frombuffer(frames, dtype=np.int16)
    if samples.size < 16000 // 2:
        raise NoSpeechError("This video's audio track is empty, so there is nothing to transcribe.")
    return samples.astype(np.float32) / 32768.0


def _load_model():
    global _model
    with _model_lock:
        if _model is not None:
            return _model
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:  # pragma: no cover - install problem
            raise TranscriptionError(
                "faster-whisper is not installed. Run: pip install -r requirements.txt"
            ) from exc
        device, compute = config.WHISPER_DEVICE, config.WHISPER_COMPUTE_TYPE
        try:
            _model = WhisperModel(config.WHISPER_MODEL, device=device, compute_type=compute)
        except Exception as exc:
            if device == "cpu":
                raise TranscriptionError(f"Could not load Whisper model '{config.WHISPER_MODEL}': {exc}") from exc
            # Missing CUDA/cuDNN libraries is the usual cause: fall back to CPU.
            log.warning("Whisper failed on %s (%s); falling back to CPU int8", device, exc)
            _model = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
        return _model


def _transcribe_local(audio: Path, duration: float, on_progress: Progress) -> dict:
    on_progress(0.02, f"Loading Whisper ({config.WHISPER_MODEL})")
    model = _load_model()
    try:
        samples = load_wav(audio)
        segments_iter, info = model.transcribe(
            samples,
            language=config.WHISPER_LANGUAGE,
            word_timestamps=True,
            vad_filter=True,
            beam_size=5,
            condition_on_previous_text=False,
        )
        total = float(getattr(info, "duration", 0) or duration or 1)
        words: list[dict] = []
        segments: list[dict] = []
        for seg in segments_iter:  # lazy generator: work happens here
            text = (seg.text or "").strip()
            if text:
                segments.append({"start": float(seg.start), "end": float(seg.end), "text": text})
            for w in seg.words or []:
                words.append({"text": w.word, "start": float(w.start), "end": float(w.end)})
            on_progress(min(seg.end / total, 1.0) * 0.96 + 0.03, "Transcribing speech")
    except (JobCancelled, NoSpeechError, TranscriptionError):
        raise
    except Exception as exc:
        raise TranscriptionError(f"Whisper failed while transcribing: {exc}") from exc
    return {
        "language": getattr(info, "language", None) or "unknown",
        "duration": total,
        "words": words,
        "segments": segments,
    }


# ---------------------------------------------------------- OpenAI API --
_CHUNK_SECONDS = 600


def _transcribe_openai(audio: Path, duration: float, on_progress: Progress) -> dict:
    import httpx

    if not config.OPENAI_API_KEY:
        raise TranscriptionError("TRANSCRIBER=openai needs OPENAI_API_KEY in backend/.env.")

    chunk_dir = audio.parent / "audio_chunks"
    chunk_dir.mkdir(exist_ok=True)
    for old in chunk_dir.glob("chunk_*.mp3"):
        old.unlink(missing_ok=True)
    try:
        vp.run_ffmpeg(
            [
                "-i", str(audio), "-f", "segment", "-segment_time", str(_CHUNK_SECONDS),
                "-c:a", "libmp3lame", "-b:a", "48k", "-ac", "1",
                str(chunk_dir / "chunk_%04d.mp3"),
            ]
        )
    except FFmpegError as exc:
        raise TranscriptionError(f"Could not prepare audio for upload: {exc.message}") from exc
    chunks = sorted(chunk_dir.glob("chunk_*.mp3"))
    if not chunks:
        raise NoSpeechError("This video's audio track is empty, so there is nothing to transcribe.")

    words: list[dict] = []
    segments: list[dict] = []
    language = "unknown"
    offset = 0.0
    with httpx.Client(timeout=httpx.Timeout(600.0, connect=20.0)) as client:
        for index, chunk in enumerate(chunks):
            on_progress(index / len(chunks), f"Transcribing part {index + 1} of {len(chunks)}")
            with chunk.open("rb") as fh:
                try:
                    resp = client.post(
                        "https://api.openai.com/v1/audio/transcriptions",
                        headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                        data={
                            "model": config.OPENAI_WHISPER_MODEL,
                            "response_format": "verbose_json",
                            "timestamp_granularities[]": ["word", "segment"],
                            **({"language": config.WHISPER_LANGUAGE} if config.WHISPER_LANGUAGE else {}),
                        },
                        files={"file": (chunk.name, fh, "audio/mpeg")},
                    )
                except httpx.HTTPError as exc:
                    raise TranscriptionError(f"Could not reach the OpenAI Whisper API: {exc}") from exc
            if resp.status_code >= 400:
                raise TranscriptionError(
                    f"OpenAI Whisper API returned {resp.status_code}: {resp.text[:240]}"
                )
            body = resp.json()
            language = body.get("language") or language
            for w in body.get("words") or []:
                words.append(
                    {"text": w.get("word", ""), "start": float(w["start"]) + offset, "end": float(w["end"]) + offset}
                )
            for s in body.get("segments") or []:
                text = (s.get("text") or "").strip()
                if text:
                    segments.append(
                        {"start": float(s["start"]) + offset, "end": float(s["end"]) + offset, "text": text}
                    )
            # Use the real chunk length so rounding in the segmenter cannot drift.
            offset += vp.probe(chunk, require_video=False)["duration"] or _CHUNK_SECONDS
    for chunk in chunks:
        chunk.unlink(missing_ok=True)
    return {"language": language, "duration": duration or offset, "words": words, "segments": segments}


# -------------------------------------------------------------- public --
def _normalise(transcript: dict) -> dict:
    """Trim whitespace, drop empty tokens and force timestamps to be monotonic."""
    clean: list[dict] = []
    last_end = 0.0
    for w in transcript["words"]:
        text = (w.get("text") or "").strip()
        if not text:
            continue
        start = max(float(w["start"]), 0.0)
        end = max(float(w["end"]), start)
        start = max(start, min(last_end, end))  # tolerate tiny overlaps from Whisper
        if end - start < 0.02:
            end = start + 0.02
        clean.append({"text": text, "start": round(start, 3), "end": round(end, 3)})
        last_end = end
    transcript["words"] = clean
    transcript["segments"] = [
        {"start": round(s["start"], 3), "end": round(max(s["end"], s["start"]), 3), "text": s["text"]}
        for s in transcript["segments"]
    ]
    return transcript


def transcribe(src: Path, work_dir: Path, duration: float, on_progress: Progress) -> dict:
    """Transcribe ``src``. Raises NoSpeechError when there is nothing usable to clip."""
    on_progress(0.0, "Extracting audio")
    audio = extract_audio(src, work_dir / "audio.wav")
    try:
        if config.TRANSCRIBER == "openai":
            transcript = _transcribe_openai(audio, duration, on_progress)
        else:
            transcript = _transcribe_local(audio, duration, on_progress)
    finally:
        audio.unlink(missing_ok=True)

    transcript = _normalise(transcript)
    if len(transcript["words"]) < config.MIN_SPEECH_WORDS:
        found = len(transcript["words"])
        raise NoSpeechError(
            "No speech was found in this video. Clips are picked from what people say, "
            f"so music-only or silent footage can't be clipped (heard {found} word{'s' if found != 1 else ''})."
        )
    on_progress(1.0, f"Transcribed {len(transcript['words']):,} words")
    return transcript
    return transcript
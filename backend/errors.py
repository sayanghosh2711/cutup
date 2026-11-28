"""Exception types shared by the pipeline modules.

Every PipelineError carries a short machine-readable ``code`` (shown to agents
and tests) and a human-readable ``message`` (shown verbatim in the UI).
"""
from __future__ import annotations


class PipelineError(Exception):
    code = "internal"

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code


class InvalidSourceError(PipelineError):
    code = "invalid_source"


class DownloadError(PipelineError):
    code = "download_failed"


class NoSpeechError(PipelineError):
    code = "no_speech"


class TranscriptionError(PipelineError):
    code = "transcription_failed"


class ScoringError(PipelineError):
    code = "scoring_failed"


class FFmpegError(PipelineError):
    code = "ffmpeg_failed"


class JobCancelled(Exception):
    """Raised inside the worker when the job was deleted while running."""

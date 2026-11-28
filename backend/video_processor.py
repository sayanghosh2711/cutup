"""FFmpeg rendering: 16:9 -> 9:16 smart crop plus burned-in animated captions.

Pipeline for one clip
---------------------
1. ``plan_crop``  - sample frames with OpenCV, find the main face, and turn its
   horizontal position into a few stable "shots" (hold, then cut when the
   subject really moves). Falls back to a center crop when OpenCV is missing,
   disabled, or finds no faces.
2. ``build_ass``  - write an .ass subtitle file. Karaoke-style captions are
   produced as one Dialogue event per spoken word, each showing the whole line
   with the active word restyled, which libass renders identically everywhere.
3. ``render_clip`` - one ffmpeg call: seek, crop, scale to 1080x1920, burn the
   .ass file, encode H.264/AAC with faststart.

Windows note: ffmpeg runs with ``cwd`` set to the clip folder and the subtitle
filter is given a bare file name, so no drive-letter/backslash escaping is ever
needed inside the filter graph.
"""
from __future__ import annotations

import json
import logging
import os
import statistics
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import config
from errors import FFmpegError, InvalidSourceError

log = logging.getLogger("cutdown.video")

OUT_W, OUT_H = 1080, 1920
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


# ===================================================================== ffmpeg
_ffmpeg_status: dict | None = None


def check_ffmpeg(refresh: bool = False) -> dict:
    """Detect ffmpeg/ffprobe and the two build features we depend on."""
    global _ffmpeg_status
    if _ffmpeg_status is not None and not refresh:
        return _ffmpeg_status
    status = {"ffmpeg": False, "ffprobe": False, "libass": False, "libx264": False, "version": None, "ok": False}

    def out(cmd: list[str]) -> str | None:
        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=20, creationflags=_NO_WINDOW,
            )
            return res.stdout if res.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None

    version = out([config.FFMPEG_PATH, "-hide_banner", "-version"])
    if version:
        status["ffmpeg"] = True
        status["version"] = version.splitlines()[0].replace("ffmpeg version ", "").split(" ")[0]
        filters = out([config.FFMPEG_PATH, "-hide_banner", "-filters"]) or ""
        encoders = out([config.FFMPEG_PATH, "-hide_banner", "-encoders"]) or ""
        status["libass"] = any(line.split()[1:2] == ["ass"] for line in filters.splitlines() if line.strip())
        status["libx264"] = "libx264" in encoders
    status["ffprobe"] = out([config.FFPROBE_PATH, "-hide_banner", "-version"]) is not None
    status["ok"] = all(status[k] for k in ("ffmpeg", "ffprobe", "libass", "libx264"))
    _ffmpeg_status = status
    return status


def ffmpeg_problem() -> str | None:
    """Human-readable reason rendering cannot work, or None when all is well."""
    s = check_ffmpeg()
    if not s["ffmpeg"] or not s["ffprobe"]:
        return (
            "FFmpeg was not found. Install it (PowerShell: winget install --id Gyan.FFmpeg -e), "
            "open a new terminal and restart the backend."
        )
    if not s["libass"] or not s["libx264"]:
        missing = ", ".join(n for n in ("libass", "libx264") if not s[n])
        return f"Your FFmpeg build is missing {missing}. Install a full build (winget install --id Gyan.FFmpeg -e)."
    return None


def _tail(text: str, limit: int = 500) -> str:
    text = " ".join(line.strip() for line in text.strip().splitlines() if line.strip())
    return text[-limit:] if text else "no error output"


def run_ffmpeg(args: list[str], cwd: Path | None = None, timeout: float | None = 3600) -> None:
    """Run a short, non-progress ffmpeg command. Raises FFmpegError on failure."""
    cmd = [config.FFMPEG_PATH, "-y", "-hide_banner", "-nostdin", "-loglevel", "error", *args]
    try:
        res = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise FFmpegError(ffmpeg_problem() or "FFmpeg could not be started.", code="ffmpeg_missing") from exc
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError("FFmpeg timed out.") from exc
    if res.returncode != 0:
        raise FFmpegError(f"FFmpeg exited with code {res.returncode}: {_tail(res.stderr)}")


def probe(path: Path, require_video: bool = True) -> dict:
    """ffprobe wrapper. Width/height are the *displayed* size (rotation applied)."""
    cmd = [
        config.FFPROBE_PATH, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, creationflags=_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise FFmpegError(ffmpeg_problem() or "ffprobe could not be started.", code="ffmpeg_missing") from exc
    except subprocess.TimeoutExpired as exc:
        raise InvalidSourceError("The file could not be read (ffprobe timed out).") from exc
    if res.returncode != 0:
        raise InvalidSourceError("This file is not a readable video. Export it as MP4 (H.264) and try again.")
    try:
        data = json.loads(res.stdout or "{}")
    except ValueError as exc:
        raise InvalidSourceError("This file is not a readable video.") from exc

    streams = data.get("streams") or []
    video = next(
        (s for s in streams
         if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")),
        None,
    )
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if require_video and video is None:
        raise InvalidSourceError("This file has no video track.")

    def num(value) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    duration = num((data.get("format") or {}).get("duration"))
    info = {"duration": duration, "has_audio": audio is not None, "has_video": video is not None,
            "width": 0, "height": 0, "fps": 0.0}
    if video:
        duration = duration or num(video.get("duration"))
        width, height = int(video.get("width") or 0), int(video.get("height") or 0)
        rotation = num((video.get("tags") or {}).get("rotate"))
        for side in video.get("side_data_list") or []:
            if "rotation" in side:
                rotation = num(side["rotation"])
        if int(abs(rotation)) % 180 == 90:
            width, height = height, width
        rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
        try:
            n, d = rate.split("/")
            fps = float(n) / float(d) if float(d) else 0.0
        except (ValueError, ZeroDivisionError):
            fps = 0.0
        info.update(duration=duration, width=width, height=height, fps=round(fps, 3))
        if require_video and (width < 16 or height < 16):
            raise InvalidSourceError("This file's video track could not be read.")
    return info


# ============================================================ caption styles
@dataclass(frozen=True)
class CaptionStyle:
    id: str
    label: str
    font: str
    size: int
    bold: bool
    primary: str            # ASS colours are &HAABBGGRR
    outline_colour: str
    back_colour: str
    outline: float
    shadow: float
    border_style: int       # 1 = outline + shadow, 3 = opaque box
    margin_v: int           # distance from the bottom edge, in 1920-high space
    max_words: int
    max_chars: int
    uppercase: bool
    strip_punctuation: bool
    active_tags: str        # override tags for the word being spoken ("" = no karaoke)
    inactive_tags: str      # override tags for the other words on the line
    spacing: float = 0.0


CAPTION_STYLES: dict[str, CaptionStyle] = {
    "bold_yellow_pop": CaptionStyle(
        id="bold_yellow_pop", label="Bold Yellow Pop",
        font="Arial Black", size=92, bold=True,
        primary="&H00FFFFFF", outline_colour="&H00000000", back_colour="&H96000000",
        outline=7, shadow=3, border_style=1, margin_v=520,
        max_words=3, max_chars=14, uppercase=True, strip_punctuation=True,
        # yellow fill + a quick scale "pop" on the spoken word
        active_tags=r"\1c&H00E1FF&\fscx86\fscy86\t(0,90,\fscx114\fscy114)\t(90,190,\fscx100\fscy100)",
        inactive_tags="",
    ),
    "clean_white": CaptionStyle(
        id="clean_white", label="Clean White",
        font="Arial", size=70, bold=True,
        primary="&H00FFFFFF", outline_colour="&H00101010", back_colour="&H78000000",
        outline=3, shadow=2, border_style=1, margin_v=500,
        max_words=4, max_chars=24, uppercase=False, strip_punctuation=False,
        # spoken word at full opacity, the rest of the line dimmed
        active_tags=r"\1a&H00&",
        inactive_tags=r"\1a&H70&",
    ),
    "minimal": CaptionStyle(
        id="minimal", label="Minimal",
        font="Arial", size=50, bold=False,
        primary="&H00FFFFFF", outline_colour="&H8C000000", back_colour="&H00000000",
        outline=14, shadow=0, border_style=3, margin_v=380,
        max_words=6, max_chars=34, uppercase=False, strip_punctuation=False,
        active_tags="", inactive_tags="", spacing=0.5,
    ),
}
DEFAULT_STYLE = "bold_yellow_pop"


def _ass_time(seconds: float) -> str:
    cs = max(int(round(seconds * 100)), 0)
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_text(text: str, style: CaptionStyle) -> str:
    """Make user/Whisper text safe inside an ASS Dialogue line."""
    text = " ".join(text.replace("\\", " ").replace("{", "(").replace("}", ")").split())
    if style.strip_punctuation:
        text = text.strip(".,;:\u2026\"\u201c\u201d")
    if style.uppercase:
        text = text.upper()
    return text


def group_words(words: list[dict], style: CaptionStyle) -> list[list[dict]]:
    """Split words into caption lines by count, width, pauses and sentence ends."""
    groups: list[list[dict]] = []
    current: list[dict] = []
    chars = 0
    for word in words:
        text = word["text"]
        if current:
            gap = word["start"] - current[-1]["end"]
            too_long = len(current) >= style.max_words or chars + 1 + len(text) > style.max_chars
            sentence_end = current[-1]["text"].rstrip("\"')\u201d").endswith((".", "?", "!"))
            if too_long or gap > 0.6 or sentence_end:
                groups.append(current)
                current, chars = [], 0
        current.append(word)
        chars += len(text) + (1 if chars else 0)
    if current:
        groups.append(current)
    return groups


def build_ass(words: list[dict], duration: float, style_id: str) -> str:
    """Return the full .ass document for a clip.

    ``words`` are ``{"text", "start", "end"}`` with times relative to the clip start.
    """
    style = CAPTION_STYLES.get(style_id) or CAPTION_STYLES[DEFAULT_STYLE]
    prepared = []
    for w in words:
        text = _ass_text(str(w.get("text", "")), style)
        if not text:
            continue
        start = min(max(float(w["start"]), 0.0), duration)
        end = min(max(float(w["end"]), start), duration)
        prepared.append({"text": text, "start": start, "end": end})
    prepared.sort(key=lambda w: w["start"])

    header = "\n".join(
        [
            "[Script Info]",
            "; Generated by Cutdown",
            "ScriptType: v4.00+",
            f"PlayResX: {OUT_W}",
            f"PlayResY: {OUT_H}",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "YCbCr Matrix: TV.709",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: Cap,{style.font},{style.size},{style.primary},{style.primary},{style.outline_colour},"
            f"{style.back_colour},{-1 if style.bold else 0},0,0,0,100,100,{style.spacing},0,"
            f"{style.border_style},{style.outline},{style.shadow},2,70,70,{style.margin_v},1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )

    events: list[str] = []
    groups = group_words(prepared, style)
    for gi, group in enumerate(groups):
        next_start = groups[gi + 1][0]["start"] if gi + 1 < len(groups) else duration
        line_start = group[0]["start"]
        line_end = min(max(group[-1]["end"] + 0.18, line_start + 0.25), max(next_start, line_start + 0.05), duration)
        if line_end - line_start < 0.03:
            continue
        if not style.active_tags:
            text = " ".join(w["text"] for w in group)
            events.append(f"Dialogue: 0,{_ass_time(line_start)},{_ass_time(line_end)},Cap,,0,0,0,,{text}")
            continue
        for wi, word in enumerate(group):
            ev_start = line_start if wi == 0 else word["start"]
            ev_end = group[wi + 1]["start"] if wi + 1 < len(group) else line_end
            ev_end = min(ev_end, line_end)
            if ev_end - ev_start < 0.02:
                continue  # zero-length word (Whisper does this for fast speech)
            parts = []
            for wj, other in enumerate(group):
                tags = style.active_tags if wj == wi else style.inactive_tags
                parts.append(f"{{\\r{tags}}}{other['text']}")
            events.append(
                f"Dialogue: 0,{_ass_time(ev_start)},{_ass_time(ev_end)},Cap,,0,0,0,,{' '.join(parts)}"
            )
    return header + "\n" + "\n".join(events) + "\n"


# ================================================================ smart crop
@dataclass
class CropPlan:
    crop_w: int
    crop_h: int
    x_expr: str       # ffmpeg expression (may depend on t)
    y: int
    mode: str         # "face" | "center" | "full"
    shots: int = 1


def _even(value: float) -> int:
    return max(int(value) // 2 * 2, 2)


def _detect_face_centers(src: Path, start: float, duration: float, sample_fps: float = 2.0):
    """Return [(t, cx | None)] where cx is the main face's centre as a 0..1 fraction of width."""
    try:
        import cv2

        model = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        if not os.path.isfile(model):  # OpenCV 5 wheels no longer bundle the cascades
            return None
        cascade = cv2.CascadeClassifier(model)
        if cascade.empty():
            return None
    except Exception:  # OpenCV missing or built without objdetect
        return None
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        return None
    samples: list[tuple[float, float | None]] = []
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        if not 1.0 <= fps <= 240.0:
            fps = 30.0
        cap.set(cv2.CAP_PROP_POS_MSEC, max(start, 0.0) * 1000.0)
        step = max(int(round(fps / sample_fps)), 1)
        for n in range(int(duration * fps)):
            if not cap.grab():
                break
            if n % step:
                continue
            ok, frame = cap.retrieve()
            if not ok or frame is None:
                continue
            h, w = frame.shape[:2]
            scale = 480.0 / w if w > 480 else 1.0
            if scale != 1.0:
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
            sw = gray.shape[1]
            min_face = max(int(sw * 0.07), 24)
            faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=6, minSize=(min_face, min_face))
            t = n / fps
            if len(faces):
                x, _y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                samples.append((t, float((x + fw / 2.0) / sw)))
            else:
                samples.append((t, None))
    except Exception as exc:  # corrupt frames etc. -> center crop
        log.warning("face detection failed (%s); using center crop", exc)
        return None
    finally:
        cap.release()
    return samples


def shots_from_samples(samples: list[tuple[float, float | None]], deadzone: float = 0.09) -> list[tuple[float, float]]:
    """Turn noisy per-sample face positions into stable (start_time, centre) shots.

    The crop holds still while the face stays within ``deadzone`` of the current
    anchor, and cuts to a new position only after two consecutive samples
    (about a second) disagree. That avoids both jitter and seasick panning.
    Returns [] when too few faces were seen to trust the track.
    """
    hits = [c for _, c in samples if c is not None]
    if len(samples) < 2 or len(hits) < max(2, int(len(samples) * 0.15)):
        return []
    # Fill gaps with the nearest known value (forward, then backward for the head).
    filled: list[float] = []
    last = next(c for _, c in samples if c is not None)
    for _, c in samples:
        last = c if c is not None else last
        filled.append(last)
    smooth = [
        statistics.median(filled[max(i - 1, 0): i + 2]) for i in range(len(filled))
    ]
    anchor = statistics.median(smooth[:3])
    shots = [(0.0, anchor)]
    pending = 0
    for i, value in enumerate(smooth):
        if abs(value - anchor) > deadzone:
            pending += 1
            if pending >= 2:
                anchor = statistics.median(smooth[i - 1: i + 3])
                shots.append((samples[i - 1][0], anchor))
                pending = 0
        else:
            pending = 0
    return shots


def plan_crop(src: Path, start: float, duration: float, src_w: int, src_h: int, face_tracking: bool) -> CropPlan:
    target = OUT_W / OUT_H
    aspect = src_w / src_h
    if abs(aspect - target) < 0.01:
        return CropPlan(_even(src_w), _even(src_h), "0", 0, "full")
    if aspect < target:
        # Narrower than 9:16 (rare): keep full width, trim top/bottom around the middle.
        crop_w = _even(src_w)
        crop_h = min(_even(src_w / target), _even(src_h))
        return CropPlan(crop_w, crop_h, "0", _even((src_h - crop_h) / 2) if src_h - crop_h >= 2 else 0, "center")

    crop_h = _even(src_h)
    crop_w = min(_even(src_h * target), _even(src_w))
    max_x = src_w - crop_w
    center_x = max_x // 2
    plan = CropPlan(crop_w, crop_h, str(center_x), 0, "center")
    if not face_tracking or max_x <= 0:
        return plan

    samples = _detect_face_centers(src, start, duration)
    shots = shots_from_samples(samples) if samples else []
    if not shots:
        return plan

    def to_x(center: float) -> int:
        return int(min(max(round(center * src_w - crop_w / 2), 0), max_x))

    merged: list[tuple[float, int]] = []
    for t, c in shots:
        x = to_x(c)
        if merged and abs(merged[-1][1] - x) < max(8, crop_w * 0.04):
            continue
        merged.append((t, x))
    # Keep the expression small: drop the shortest shots first.
    while len(merged) > 24:
        lengths = [
            (merged[i + 1][0] if i + 1 < len(merged) else duration) - merged[i][0] for i in range(len(merged))
        ]
        victim = min(range(1, len(merged)), key=lambda i: lengths[i])
        merged.pop(victim)

    expr = str(merged[-1][1])
    for i in range(len(merged) - 2, -1, -1):
        expr = f"if(lt(t,{merged[i + 1][0]:.3f}),{merged[i][1]},{expr})"
    return CropPlan(crop_w, crop_h, expr, 0, "face", shots=len(merged))


# ==================================================================== render
def render_clip(
    src: Path,
    out_path: Path,
    start: float,
    end: float,
    words: list[dict],
    style_id: str,
    video: dict,
    on_progress: Callable[[float], None] | None = None,
    face_tracking: bool | None = None,
) -> dict:
    """Render one vertical clip. ``words`` use clip-relative times.

    Writes ``<out>.ass`` and ``<out>.log`` next to the output. The MP4 is
    encoded to a temp name and moved into place only on success, so a failed
    render never leaves a broken file behind.
    """
    duration = round(end - start, 3)
    if duration <= 0:
        raise FFmpegError("Clip has no duration.")
    work_dir = out_path.parent
    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_name = out_path.stem + ".part.mp4"
    ass_name = out_path.stem + ".ass"
    log_path = work_dir / (out_path.stem + ".log")

    tracking = config.FACE_TRACKING if face_tracking is None else face_tracking
    plan = plan_crop(src, start, duration, int(video["width"]), int(video["height"]), tracking)

    filters = [
        f"crop={plan.crop_w}:{plan.crop_h}:'{plan.x_expr}':{plan.y}",
        f"scale={OUT_W}:{OUT_H}:flags=lanczos",
        "setsar=1",
    ]
    has_captions = any(str(w.get("text", "")).strip() for w in words)
    if has_captions:
        (work_dir / ass_name).write_text(build_ass(words, duration, style_id), encoding="utf-8")
        filters.append(f"ass={ass_name}")  # relative to cwd: no path escaping needed

    cmd = [
        config.FFMPEG_PATH, "-y", "-hide_banner", "-nostdin", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
        "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}",
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", ",".join(filters),
        "-c:v", "libx264", "-preset", config.FFMPEG_PRESET, "-crf", str(config.FFMPEG_CRF),
        "-pix_fmt", "yuv420p", "-profile:v", "high",
        "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-ar", "48000",
        "-movflags", "+faststart",
        tmp_name,
    ]

    proc = None
    try:
        with log_path.open("w", encoding="utf-8", errors="replace") as log_file:
            try:
                proc = subprocess.Popen(
                    cmd, cwd=work_dir, stdout=subprocess.PIPE, stderr=log_file,
                    text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
                )
            except FileNotFoundError as exc:
                raise FFmpegError(ffmpeg_problem() or "FFmpeg could not be started.", code="ffmpeg_missing") from exc
            assert proc.stdout is not None
            for line in proc.stdout:
                key, _, value = line.strip().partition("=")
                if key in ("out_time_us", "out_time_ms") and value.lstrip("-").isdigit() and on_progress:
                    # Both keys are microseconds (a long-standing ffmpeg quirk).
                    on_progress(min(max(int(value) / 1_000_000 / duration, 0.0), 0.99))
            code = proc.wait()
        if code != 0:
            raise FFmpegError(
                f"FFmpeg could not render this clip (exit code {code}): "
                f"{_tail(log_path.read_text(encoding='utf-8', errors='replace'))}"
            )
        tmp_path = work_dir / tmp_name
        if not tmp_path.is_file() or tmp_path.stat().st_size < 1024:
            raise FFmpegError("FFmpeg finished but produced an empty file.")
        os.replace(tmp_path, out_path)
    finally:
        if proc is not None and proc.poll() is None:  # cancelled or crashed mid-read
            proc.kill()
            proc.wait()
        (work_dir / tmp_name).unlink(missing_ok=True)

    log_path.unlink(missing_ok=True)
    if on_progress:
        on_progress(1.0)
    return {"crop_mode": plan.mode, "shots": plan.shots}


def make_thumbnail(video_path: Path, thumb_path: Path, at: float = 1.0) -> bool:
    try:
        run_ffmpeg(
            ["-ss", f"{at:.2f}", "-i", str(video_path), "-frames:v", "1", "-vf", "scale=270:-2", "-q:v", "4",
             str(thumb_path)],
            timeout=120,
        )
        return thumb_path.is_file()
    except FFmpegError as exc:
        log.warning("thumbnail failed: %s", exc.message)
        return False


def face_tracking_available() -> bool:
    """True when OpenCV and its bundled face model can be loaded."""
    try:
        import cv2

        return os.path.isfile(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
    except Exception:
        return False

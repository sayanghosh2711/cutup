"""Pick the most engaging moments of a transcript.

``find_viral_clips`` asks the configured LLM (Anthropic, OpenAI or Gemini - all
called over plain HTTPS, no vendor SDKs) for candidate clips as JSON, then
*verifies and repairs* everything it returns before the rest of the pipeline
sees it:

* timestamps are snapped to sentence boundaries taken from the word timings,
* durations are forced into the allowed window for the chosen target length,
* clips shorter than 15 s, overlapping clips and malformed items are dropped,
* ``transcript_slice`` is rebuilt from the real words (never trusted from the LLM).

If no key is configured, or the LLM fails after retries, a deterministic
heuristic scorer takes over so the pipeline still produces clips; the job then
carries a warning that the UI shows.

Every clip returned has::

    {title, hook, start_time, end_time, virality_score (1-100), reason, transcript_slice}
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import dataclass
from typing import Callable

import config
from errors import ScoringError

log = logging.getLogger("cutdown.scorer")

Progress = Callable[[float, str], None]

_CHUNK_CHARS = 45_000      # transcript characters sent per LLM request
_CHUNK_OVERLAP_UNITS = 8   # sentences repeated between consecutive chunks
_HTTP_TIMEOUT = 180.0


# ------------------------------------------------------------------ units --
@dataclass
class Unit:
    """A sentence-like span of speech: the smallest thing a clip can start/end on."""
    start: float
    end: float
    text: str


def build_units(transcript: dict) -> list[Unit]:
    words = transcript["words"]
    punctuated = sum(1 for w in words if w["text"][-1:] in ".?!") >= max(3, len(words) // 80)
    units: list[Unit] = []
    if punctuated:
        current: list[dict] = []
        for i, word in enumerate(words):
            current.append(word)
            nxt = words[i + 1] if i + 1 < len(words) else None
            sentence_end = word["text"].rstrip("\"')\u201d").endswith((".", "?", "!"))
            long_pause = nxt is not None and nxt["start"] - word["end"] > 1.0
            too_long = word["end"] - current[0]["start"] > 14.0
            if nxt is None or sentence_end or long_pause or too_long:
                units.append(Unit(current[0]["start"], current[-1]["end"], " ".join(w["text"] for w in current)))
                current = []
    else:
        # Word tokens carry no punctuation (OpenAI Whisper API): use its segments.
        for seg in transcript["segments"]:
            if seg["end"] > seg["start"] and seg["text"].strip():
                units.append(Unit(seg["start"], seg["end"], seg["text"].strip()))
        if not units and words:
            units.append(Unit(words[0]["start"], words[-1]["end"], " ".join(w["text"] for w in words)))
    return units


def length_window(target: int) -> tuple[float, float]:
    """Allowed clip duration (seconds) for a target length of 30, 45 or 60."""
    return max(config.MIN_CLIP_SECONDS, round(target * 0.67)), round(target * 1.25)


def fit_window(i: int, j: int, units: list[Unit], lo: float, hi: float, video_duration: float):
    """Adjust unit range [i, j] so its duration lands in [lo, hi] where possible.

    Returns (start_time, end_time) or None if the result is shorter than the
    hard 15-second minimum.
    """
    i = min(max(i, 0), len(units) - 1)
    j = min(max(j, i), len(units) - 1)

    def span() -> float:
        return units[j].end - units[i].start

    while j > i and span() > hi:           # too long: give up trailing sentences
        j -= 1
    while span() < lo and j + 1 < len(units) and units[j + 1].end - units[i].start <= hi:
        j += 1                             # too short: let the thought continue
    while span() < lo and i > 0 and units[j].end - units[i - 1].start <= hi:
        i -= 1                             # ...or add lead-in context
    start = max(units[i].start - 0.10, 0.0)
    end = min(units[j].end + 0.25, video_duration) if video_duration else units[j].end + 0.25
    if end - start > hi:                   # one very long sentence
        end = start + hi
    if end - start < config.MIN_CLIP_SECONDS:
        return None
    return round(start, 2), round(end, 2)


def slice_text(words: list[dict], start: float, end: float) -> str:
    return " ".join(
        w["text"] for w in words if start <= (w["start"] + w["end"]) / 2 <= end and w["text"].strip()
    )


# ------------------------------------------------------------------- LLMs --
SYSTEM_PROMPT = """You are a senior short-form video editor who has cut thousands of \
TikToks, Reels and YouTube Shorts from long-form interviews, podcasts and talks. \
You know what makes people stop scrolling: a strong first three seconds, a single \
clear idea, emotional or informational payoff, and an ending that feels complete.

You will receive a transcript as numbered lines, each with its start and end time \
in seconds: `[line] start-end text`.

Select the moments with the highest viral potential. For every clip:
- It must work with zero outside context. Never start mid-thought or on a pronoun \
whose referent is outside the clip.
- It must open on the hook: a bold claim, a surprising fact, a question, a story \
beat, or a strong opinion. If the best hook is one line later, start there.
- It must end on a finished sentence, ideally the payoff or punchline.
- start_time MUST be the start time of a transcript line and end_time MUST be the \
end time of a transcript line, copied exactly.
- Clips must not overlap each other.

Score virality from 1 to 100 and be calibrated, not generous: 90+ is a rare \
standout that could carry a channel, 75-89 is strong, 60-74 is solid but \
ordinary, below 60 is filler. Use the full range and avoid ties.

Respond with a single JSON object and nothing else - no prose, no code fences:
{"clips": [{"title": "...", "hook": "...", "start_time": 0.0, "end_time": 0.0, \
"virality_score": 0, "reason": "...", "transcript_slice": "..."}]}

Field rules:
- title: at most 60 characters, specific, written like a caption a creator would post.
- hook: the opening line of the clip, quoted from the transcript.
- reason: one or two sentences on why this hook works and who will share it.
- transcript_slice: the first sentence of the clip, verbatim."""


def _user_prompt(lines: str, count: int, target: int, lo: float, hi: float) -> str:
    return (
        f"Find up to {count} clips. Target length: about {target} seconds each; "
        f"every clip must be between {lo:.0f} and {hi:.0f} seconds long "
        "(end_time minus start_time). Fewer, better clips beat padding the list.\n\n"
        f"Transcript:\n{lines}"
    )


class _Retryable(Exception):
    pass


def _post(url: str, headers: dict, payload: dict) -> dict:
    import httpx

    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=_HTTP_TIMEOUT)
    except httpx.HTTPError as exc:
        raise _Retryable(f"network error: {exc.__class__.__name__}") from exc
    if resp.status_code in (408, 409, 429) or resp.status_code >= 500:
        raise _Retryable(f"HTTP {resp.status_code}")
    if resp.status_code >= 400:
        detail = resp.text[:300].replace("\n", " ")
        raise ScoringError(f"{config.LLM_PROVIDER} API rejected the request (HTTP {resp.status_code}): {detail}")
    try:
        return resp.json()
    except ValueError as exc:
        raise _Retryable("non-JSON HTTP response") from exc


def _call_anthropic(system: str, user: str) -> str:
    body = _post(
        "https://api.anthropic.com/v1/messages",
        {
            "x-api-key": config.ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        {
            "model": config.ANTHROPIC_MODEL,
            "max_tokens": 4096,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        },
    )
    return "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")


def _call_openai(system: str, user: str) -> str:
    body = _post(
        "https://api.openai.com/v1/chat/completions",
        {"Authorization": f"Bearer {config.OPENAI_API_KEY}", "Content-Type": "application/json"},
        {
            "model": config.OPENAI_MODEL,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        },
    )
    choices = body.get("choices") or [{}]
    return (choices[0].get("message") or {}).get("content") or ""


def _call_gemini(system: str, user: str) -> str:
    body = _post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{config.GEMINI_MODEL}:generateContent",
        {"x-goog-api-key": config.GEMINI_API_KEY, "Content-Type": "application/json"},
        {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        },
    )
    candidates = body.get("candidates") or [{}]
    parts = (candidates[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts)


_PROVIDERS = {"anthropic": _call_anthropic, "openai": _call_openai, "gemini": _call_gemini}


def parse_llm_json(text: str) -> list[dict]:
    """Extract the clips array from an LLM reply, tolerating fences and stray prose."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I)
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        for opener, closer in (("{", "}"), ("[", "]")):
            a, b = text.find(opener), text.rfind(closer)
            if a != -1 and b > a:
                try:
                    data = json.loads(text[a: b + 1])
                    break
                except ValueError:
                    continue
    if isinstance(data, dict):
        data = data.get("clips", data.get("segments"))
    if not isinstance(data, list):
        raise ValueError("reply did not contain a JSON list of clips")
    return [item for item in data if isinstance(item, dict)]


def _ask_llm(user_prompt: str) -> list[dict]:
    call = _PROVIDERS[config.LLM_PROVIDER]
    last = "unknown error"
    for attempt in range(3):
        try:
            return parse_llm_json(call(SYSTEM_PROMPT, user_prompt))
        except _Retryable as exc:
            last = str(exc)
        except ValueError as exc:  # unparseable reply: ask again
            last = f"unreadable reply ({exc})"
        log.warning("LLM attempt %d failed: %s", attempt + 1, last)
        if attempt < 2:
            time.sleep(2 + attempt * 4)
    raise ScoringError(f"{config.LLM_PROVIDER} did not return usable results after 3 attempts ({last}).")


# -------------------------------------------------------------- validation --
def _to_float(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        value = value.strip()
        try:
            return float(value)
        except ValueError:
            match = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{1,2}(?:\.\d+)?)", value)  # "1:02:03.5" / "02:03"
            if match:
                h, m, s = match.groups()
                return int(h or 0) * 3600 + int(m) * 60 + float(s)
    return None


def _text(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit].strip()


def normalise_candidates(
    raw: list[dict], units: list[Unit], words: list[dict], lo: float, hi: float, video_duration: float
) -> list[dict]:
    """Validate LLM items and snap them onto real sentence boundaries."""
    clips: list[dict] = []
    for item in raw:
        start = _to_float(item.get("start_time", item.get("start")))
        end = _to_float(item.get("end_time", item.get("end")))
        if start is None or end is None or end <= start:
            continue
        i = min(range(len(units)), key=lambda k: abs(units[k].start - start))
        j = min(range(len(units)), key=lambda k: abs(units[k].end - end))
        fitted = fit_window(i, max(j, i), units, lo, hi, video_duration)
        if not fitted:
            continue
        s, e = fitted
        body = slice_text(words, s, e)
        if len(body.split()) < 8:  # a "clip" over silence or music
            continue
        score = _to_float(item.get("virality_score", item.get("score")))
        score = int(round(min(max(score if score is not None else 50, 1), 100)))
        first_sentence = re.split(r"(?<=[.?!])\s", body, maxsplit=1)[0]
        clips.append(
            {
                "title": _text(item.get("title"), 80) or _title_from(body),
                "hook": _text(item.get("hook"), 240) or _text(first_sentence, 240),
                "start_time": s,
                "end_time": e,
                "virality_score": score,
                "reason": _text(item.get("reason"), 400) or "Selected by the model as a self-contained, engaging moment.",
                "transcript_slice": body,
            }
        )
    return clips


def dedupe_and_rank(clips: list[dict], limit: int) -> list[dict]:
    """Highest score first; drop any clip that mostly overlaps a better one."""
    kept: list[dict] = []
    for clip in sorted(clips, key=lambda c: (-c["virality_score"], c["start_time"])):
        dur = clip["end_time"] - clip["start_time"]
        clash = False
        for other in kept:
            overlap = min(clip["end_time"], other["end_time"]) - max(clip["start_time"], other["start_time"])
            if overlap > 0.4 * min(dur, other["end_time"] - other["start_time"]):
                clash = True
                break
        if not clash:
            kept.append(clip)
        if len(kept) >= limit:
            break
    return kept


# --------------------------------------------------------------- heuristic --
_POWER_WORDS = {
    "secret", "mistake", "mistakes", "never", "always", "nobody", "everyone", "truth", "lie", "wrong",
    "biggest", "worst", "best", "crazy", "insane", "actually", "honestly", "money", "million", "billion",
    "free", "stop", "imagine", "problem", "reason", "why", "how", "story", "changed", "realized", "learned",
    "surprising", "shocking", "simple", "trick", "rule", "fail", "failed", "love", "hate", "fear", "win",
}
_HOOK_STARTS = (
    "what if", "here's", "here is", "the reason", "the truth", "the problem", "the biggest", "most people",
    "nobody", "no one", "i was", "i used to", "when i", "let me tell", "imagine", "stop", "don't", "never",
    "you need", "you should", "you don't", "if you", "why", "how", "this is", "there's a", "the first",
)


def _title_from(text: str) -> str:
    words = text.split()[:9]
    title = " ".join(words).strip(" ,;:-")
    return (title[:1].upper() + title[1:])[:80] or "Untitled clip"


def _heuristic_score(first: str, body: str, duration: float) -> tuple[int, list[str]]:
    low_first, tokens = first.lower(), re.findall(r"[a-z']+", body.lower())
    score, reasons = 42.0, []
    if "?" in first:
        score += 9
        reasons.append("opens on a question")
    if low_first.startswith(_HOOK_STARTS):
        score += 9
        reasons.append("starts with a pattern-interrupt phrase")
    if re.search(r"\d", first):
        score += 5
        reasons.append("leads with a concrete number")
    power = sum(1 for t in tokens if t in _POWER_WORDS)
    if power:
        score += min(power * 1.6, 11)
        reasons.append("uses emotionally loaded language")
    you = sum(1 for t in tokens if t in ("you", "your", "you're"))
    if tokens and you / len(tokens) > 0.025:
        score += 5
        reasons.append("speaks directly to the viewer")
    rate = len(tokens) / max(duration, 1)
    if rate > 2.6:
        score += 6
        reasons.append("fast, dense delivery")
    elif rate < 1.5:
        score -= 8
    if body.count("?") >= 2:
        score += 3
    if len(first.split()) <= 14:
        score += 3
    return int(min(max(score, 20), 88)), reasons


def heuristic_clips(
    units: list[Unit], words: list[dict], target: int, lo: float, hi: float, video_duration: float, limit: int
) -> list[dict]:
    candidates: list[dict] = []
    for i in range(len(units)):
        j = i
        while j + 1 < len(units) and units[j].end - units[i].start < target:
            j += 1
        fitted = fit_window(i, j, units, lo, hi, video_duration)
        if not fitted:
            continue
        s, e = fitted
        body = slice_text(words, s, e)
        if len(body.split()) < 8:
            continue
        first = re.split(r"(?<=[.?!])\s", body, maxsplit=1)[0]
        score, reasons = _heuristic_score(first, body, e - s)
        why = (
            "Picked by the built-in scorer: " + ", ".join(reasons[:3]) + "."
            if reasons else "Picked by the built-in scorer as a complete, steadily paced passage."
        )
        candidates.append(
            {
                "title": _title_from(first),
                "hook": _text(first, 240),
                "start_time": s,
                "end_time": e,
                "virality_score": score,
                "reason": why,
                "transcript_slice": body,
            }
        )
    return dedupe_and_rank(candidates, limit)


# ------------------------------------------------------------------ public --
def clip_budget(video_duration: float, target: int) -> int:
    """How many clips to ask for: roughly one per 1.5x target length of footage."""
    return int(min(max(round(video_duration / (target * 1.5)), 1), config.MAX_CLIPS))


def find_viral_clips(transcript: dict, target_length: int, video_duration: float, on_progress: Progress):
    """Return (clips, meta). ``meta`` = {"provider", "model", "warnings": [...]}."""
    words = transcript["words"]
    units = build_units(transcript)
    lo, hi = length_window(target_length)
    limit = clip_budget(video_duration, target_length)
    meta = {"provider": "heuristic", "model": None, "warnings": []}
    if not units:
        return [], meta

    status = config.llm_status()
    use_llm = status["provider"] in _PROVIDERS and status["configured"]
    if status["provider"] in _PROVIDERS and not status["configured"]:
        meta["warnings"].append(
            f"No API key is set for {status['provider']}, so clips were ranked by the built-in scorer. "
            "Add a key in backend/.env for LLM-quality picks."
        )

    clips: list[dict] = []
    if use_llm:
        # Split long transcripts into overlapping chunks of numbered lines.
        chunks: list[list[int]] = []
        current: list[int] = []
        size = 0
        for idx, unit in enumerate(units):
            line_len = len(unit.text) + 24
            if current and size + line_len > _CHUNK_CHARS:
                chunks.append(current)
                current = current[-_CHUNK_OVERLAP_UNITS:]
                size = sum(len(units[k].text) + 24 for k in current)
            current.append(idx)
            size += line_len
        if current:
            chunks.append(current)
        per_chunk = limit if len(chunks) == 1 else min(limit, max(2, math.ceil(limit * 1.5 / len(chunks)) + 1))

        raw: list[dict] = []
        try:
            for n, chunk in enumerate(chunks):
                on_progress(n / len(chunks), f"Reading the transcript for hooks ({n + 1}/{len(chunks)})")
                lines = "\n".join(
                    f"[{k}] {units[k].start:.2f}-{units[k].end:.2f} {units[k].text}" for k in chunk
                )
                raw.extend(_ask_llm(_user_prompt(lines, per_chunk, target_length, lo, hi)))
            clips = dedupe_and_rank(normalise_candidates(raw, units, words, lo, hi, video_duration), limit)
            meta.update(provider=status["provider"], model=status["model"])
            if not clips:
                meta["warnings"].append(
                    "The LLM returned no usable clips, so the built-in scorer was used instead."
                )
        except ScoringError as exc:
            log.warning("LLM scoring failed, using heuristic: %s", exc.message)
            meta["warnings"].append(f"LLM scoring failed: {exc.message} The built-in scorer was used instead.")
            clips = []

    if not clips:
        on_progress(0.6, "Ranking moments with the built-in scorer")
        clips = heuristic_clips(units, words, target_length, lo, hi, video_duration, limit)
        meta.update(provider="heuristic", model=None)

    on_progress(1.0, f"Found {len(clips)} clip{'s' if len(clips) != 1 else ''}")
    return clips, meta

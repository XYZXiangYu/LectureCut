"""Extract word-level timestamps from Gemini Transcribe 1 responses and build SRT/VTT subtitles."""

from __future__ import annotations

import math
import re
import textwrap
from dataclasses import dataclass
from typing import Any, Iterable


@dataclass
class WordTiming:
    text: str
    start: float  # seconds
    end: float  # seconds
    speaker: str | None = None


@dataclass
class SubtitleCue:
    index: int
    start: float
    end: float
    text: str
    speaker: str | None = None


_SENTENCE_END_RE = re.compile(r"[.!?…]+[\"'”’)\]]*$")
_CLAUSE_END_RE = re.compile(r"[,;:]+[\"'”’)\]]*$")


def parse_timestamp(value: Any) -> float | None:
    """Convert common Gemini/protobuf timestamp representations into seconds (float)."""
    try:
        seconds = _parse_timestamp(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return seconds if seconds is not None and math.isfinite(seconds) else None


def _parse_timestamp(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        if "seconds" in value or "nanos" in value:
            secs = float(value.get("seconds", 0) or 0)
            nanos = float(value.get("nanos", 0) or 0)
            return secs + nanos / 1e9
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        if s.endswith("ms"):
            return float(s[:-2]) / 1000.0
        if s.endswith("s"):
            return float(s[:-1])
        if ":" in s:
            parts = s.replace(",", ".").split(":")
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
            if len(parts) == 2:
                return int(parts[0]) * 60 + float(parts[1])
        try:
            return float(s)
        except ValueError:
            return None
    # Protobuf Duration-like object
    if hasattr(value, "seconds") or hasattr(value, "nanos"):
        secs = float(getattr(value, "seconds", 0) or 0)
        nanos = float(getattr(value, "nanos", 0) or 0)
        return secs + nanos / 1e9
    return None


def _to_plain(obj: Any) -> Any:
    """Recursively convert SDK / Pydantic objects into plain dicts and lists."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_plain(item) for item in obj]
    if hasattr(obj, "model_dump"):
        return _to_plain(obj.model_dump())
    if hasattr(obj, "to_dict"):
        return _to_plain(obj.to_dict())
    if hasattr(obj, "__dict__"):
        return {k: _to_plain(v) for k, v in vars(obj).items() if not k.startswith("_")}
    return obj


def _try_word_from_dict(node: dict[str, Any]) -> WordTiming | None:
    """Try to interpret a dict as a single word-timing record."""
    text = node.get("word") or node.get("text") or node.get("token")
    if not isinstance(text, str) or not text.strip():
        return None

    start_raw = (
        node.get("start_offset")
        if "start_offset" in node
        else node.get("start_time")
        if "start_time" in node
        else node.get("start")
    )
    end_raw = (
        node.get("end_offset")
        if "end_offset" in node
        else node.get("end_time")
        if "end_time" in node
        else node.get("end")
    )

    start = parse_timestamp(start_raw)
    end = parse_timestamp(end_raw)
    if start is None or end is None:
        return None

    speaker = node.get("speaker") or node.get("speaker_label") or node.get("speaker_tag")
    if speaker is not None:
        speaker = str(speaker)

    return WordTiming(text=text.strip(), start=start, end=max(end, start), speaker=speaker)


def extract_words(response_or_data: Any) -> list[WordTiming]:
    """Walk a Gemini Transcribe 1 response (SDK object, JSON dict/list, or chunked bundle) and extract WordTiming items."""
    plain = _to_plain(response_or_data)

    # Support multi-chunk bundles saved by transcribe.py:
    # {"chunks": [{"index": 0, "offset_seconds": 0.0, "response": {...}}, ...]}
    if isinstance(plain, dict) and isinstance(plain.get("chunks"), list):
        merged: list[WordTiming] = []
        for chunk in plain["chunks"]:
            if not isinstance(chunk, dict):
                continue
            offset = parse_timestamp(chunk.get("offset_seconds", 0.0))
            if offset is None or offset < 0:
                raise ValueError("Invalid chunk offset.")
            chunk_words = extract_words(chunk.get("response"))
            for w in chunk_words:
                merged.append(
                    WordTiming(
                        text=w.text,
                        start=w.start + offset,
                        end=w.end + offset,
                        speaker=w.speaker,
                    )
                )
        merged.sort(key=lambda w: w.start)
        return merged

    words: list[WordTiming] = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return

        # If this dict itself looks like a word-level annotation/item, record it.
        # Avoid mistaking a container that holds a `words` or `annotations` list for a single word.
        has_word_children = isinstance(node.get("words"), list) or isinstance(node.get("annotations"), list)
        if not has_word_children:
            word = _try_word_from_dict(node)
            if word is not None:
                words.append(word)
                return

        for value in node.values():
            if isinstance(value, (dict, list)):
                walk(value)

    walk(plain)
    words.sort(key=lambda w: w.start)
    return words


def transcript_text(words: list[dict], include_speakers=False) -> str:
    """Readable paragraphs independent of caption wrapping and edit decisions."""
    paragraphs, tokens = [], []
    previous = None
    for word in words:
        if previous and (word.get("speaker") != previous.get("speaker")
                         or word["start"] - previous["end"] >= 2
                         or (len(tokens) >= 65 and _SENTENCE_END_RE.search(previous["text"]))
                         or len(tokens) >= 150):
            paragraphs.append(" ".join(tokens))
            tokens = []
        if not tokens and include_speakers and word.get("speaker"):
            tokens.append(f'[{word["speaker"]}]')
        tokens.append(" ".join(word["text"].split()))
        previous = word
    if tokens:
        paragraphs.append(" ".join(tokens))
    return "\n\n".join(re.sub(r" +([,.;:!?%…])", r"\1", p) for p in paragraphs)


def _wrap_lines(words: list[str], max_chars_per_line: int, max_lines: int) -> str | None:
    """Wrap words into up to `max_lines` balanced lines."""
    full_text = " ".join(words)
    if len(full_text) <= max_chars_per_line:
        return full_text
    if max_lines == 1:
        return None

    # Try to split into 2 balanced lines for readability
    if max_lines == 2:
        best_split = None
        best_diff = float("inf")
        for i in range(1, len(words)):
            line1 = " ".join(words[:i])
            line2 = " ".join(words[i:])
            if len(line1) <= max_chars_per_line and len(line2) <= max_chars_per_line:
                diff = abs(len(line1) - len(line2))
                if _CLAUSE_END_RE.search(line1) or _SENTENCE_END_RE.search(line1):
                    diff -= 8
                if diff < best_diff:
                    best_diff = diff
                    best_split = (line1, line2)
        if best_split is not None:
            return f"{best_split[0]}\n{best_split[1]}"

    lines = textwrap.wrap(full_text, width=max_chars_per_line, break_on_hyphens=False,
                          break_long_words=len(words) == 1)
    if len(lines) > max_lines or any(len(line) > max_chars_per_line for line in lines):
        return None
    return "\n".join(lines)


def group_words_into_cues(
    words: Iterable[WordTiming],
    *,
    max_chars_per_line: int = 42,
    max_lines: int = 2,
    max_words: int = 14,
    max_duration: float = 5.0,
    pause_threshold: float = 0.6,
    include_speakers: bool = False,
    min_duration: float = 0.8,
    target_cps: float = 17.0,
    max_cps: float = 20.0,
    min_gap: float = 0.06,
    media_duration: float | None = None,
) -> list[SubtitleCue]:
    """Choose feasible cue boundaries by dynamic programming, then fit display times."""
    if min(max_chars_per_line, max_lines, max_words) < 1:
        raise ValueError("Character, line and word limits must be positive.")
    if (not all(math.isfinite(v) for v in (min_duration, max_duration, min_gap,
                                          pause_threshold, target_cps, max_cps))
            or min(min_duration, min_gap, pause_threshold) < 0
            or max_duration < .001 or not 0 < target_cps <= max_cps):
        raise ValueError("Invalid subtitle timing or reading speed.")
    word_list = list(words)
    if not word_list:
        return []
    n = len(word_list)
    cost = [math.inf] * n + [0.]
    choices = {}
    for i in range(n - 1, -1, -1):
        first = word_list[i]
        if not (math.isfinite(first.start) and math.isfinite(first.end) and
                first.start >= 0 and first.end >= first.start and
                (not i or first.start >= word_list[i-1].start)):
            raise ValueError(f"Invalid word timing at index {i}.")
        tokens = []
        end = first.start
        inside_sentence_breaks = 0
        for j in range(i, min(n, i + max_words)):
            w = word_list[j]
            if j > i:
                previous = word_list[j-1]
                if (w.start - previous.end >= pause_threshold - 1e-9
                        or (include_speakers and w.speaker != first.speaker)):
                    break
                inside_sentence_breaks += bool(_SENTENCE_END_RE.search(previous.text))
            end = max(end, w.end)
            if j > i and end - first.start > max_duration + 1e-9:
                break
            label = f"[{w.speaker}] " if include_speakers and w.speaker and j == i else ""
            tokens.append(label + w.text)
            wrapped = _wrap_lines(tokens, max_chars_per_line, max_lines)
            if wrapped is None:
                if i == j:
                    raise ValueError(f"Word or speaker label at {w.start:g}s exceeds cue capacity.")
                break
            following = word_list[j+1].start if j+1 < n else math.inf
            available = min(max_duration, following - min_gap - first.start)
            chars = len(wrapped)
            # Soft constraints allow rapid speech without dropping text.
            score = 1.0 + 1.6 * inside_sentence_breaks
            score += 12 * max(0., min_duration - available) ** 2
            score += 60 * max(0., min(.5, min_duration) - available) ** 2
            score += 6 * max(0., chars / max_cps - available) ** 2
            score += max(0., chars / target_cps - available) ** 2
            if j+1 < n and not _SENTENCE_END_RE.search(w.text):
                score += .3 if _CLAUSE_END_RE.search(w.text) else 1.0
            if score + cost[j+1] < cost[i]:
                cost[i] = score + cost[j+1]
                choices[i] = (j+1, wrapped, end)

    cues = []
    i = 0
    while i < n:
        first = word_list[i]
        i, text, end = choices[i]
        # Quantize only once, at the same precision used by SRT and WebVTT.
        start_ms = max(round(first.start * 1000), round(cues[-1].end * 1000) if cues else 0)
        stop_ms = start_ms + math.floor(max_duration * 1000)
        if media_duration is not None:
            stop_ms = min(stop_ms, math.floor(media_duration * 1000 + 1e-6))
        if i < n:
            next_ms = round(word_list[i].start * 1000)
            stop_ms = min(stop_ms, max(start_ms + 1, next_ms - round(min_gap * 1000)))
        if stop_ms <= start_ms:
            raise ValueError("No display time left for a subtitle. Check source timings.")
        ideal = max(round(end * 1000), start_ms + round(1000 * max(min_duration, len(text) / target_cps)))
        end_ms = min(stop_ms, max(start_ms + 1, ideal))
        cues.append(SubtitleCue(len(cues)+1, start_ms / 1000, end_ms / 1000, text, first.speaker))
    _share_display_time(cues, min_duration, max_duration, min_gap, max_cps)
    return cues


def _share_display_time(cues: list[SubtitleCue], minimum: float, maximum: float,
                        gap: float, max_cps: float) -> None:
    """Give brief cues up to 120 ms per side without crowding the next cue."""
    def spare(cue: SubtitleCue) -> int:
        needed = min(math.floor(maximum * 1000),
                     math.ceil(1000 * max(minimum, len(cue.text) / max_cps)))
        return round(1000 * (cue.end - cue.start)) - needed

    for i, cue in enumerate(cues):
        if spare(cue) >= 0:
            continue
        # A small lead-in can use empty time immediately before the first word.
        earliest = cues[i-1].end + gap if i else 0
        lead = min(120, -spare(cue), max(0, round(1000 * (cue.start - earliest))))
        cue.start = round(cue.start - lead / 1000, 3)
        if spare(cue) < 0 and i + 1 < len(cues):
            following = cues[i+1]
            slack = max(0, round(1000 * (following.start - gap - cue.end)))
            extra = min(120, -spare(cue), slack + max(0, spare(following)))
            cue.end = round(cue.end + extra / 1000, 3)
            following.start = round(following.start + max(0, extra - slack) / 1000, 3)


def format_srt_time(seconds: float) -> str:
    """Format seconds as HH:MM:SS,mmm for SRT."""
    total_ms = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1_000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_vtt_time(seconds: float) -> str:
    """Format seconds as HH:MM:SS.mmm for WebVTT."""
    return format_srt_time(seconds).replace(",", ".")


def cues_to_srt(cues: Iterable[SubtitleCue]) -> str:
    """Render subtitle cues as an SRT string."""
    blocks = [
        f"{cue.index}\n{format_srt_time(cue.start)} --> {format_srt_time(cue.end)}\n{cue.text}"
        for cue in cues
    ]
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def cues_to_vtt(cues: Iterable[SubtitleCue]) -> str:
    """Render subtitle cues as a WebVTT string."""
    blocks = [
        f"{format_vtt_time(cue.start)} --> {format_vtt_time(cue.end)}\n{cue.text}"
        for cue in cues
    ]
    if not blocks:
        return "WEBVTT\n"
    return "WEBVTT\n\n" + "\n\n".join(blocks) + "\n"

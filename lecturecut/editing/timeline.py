"""Reversible edits. All intervals are half-open and refer to the uncut source."""

from __future__ import annotations

import json
import math
from bisect import bisect_right
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path

from lecturecut.subtitles.subtitle_builder import WordTiming


def load_timeline(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["version"] != 1:
        raise ValueError("Unsupported timeline version.")
    if not 1 <= Fraction(data["source"]["fps"]) <= 240:
        raise ValueError("Invalid timeline frame rate.")
    timeline_segments(data)
    return data


@dataclass(frozen=True)
class Keep:
    start: int
    end: int
    output: int
    compressed: int | None = None

    @property
    def length(self) -> int:
        return self.compressed or self.end - self.start

    @property
    def rate(self) -> float:
        return (self.end - self.start) / self.length


def correct_words(words: list[WordTiming], speech: list, duration: float,
                  offset: float = 0.0) -> tuple[list[WordTiming], dict]:
    """Constrain implausibly long tails using local speech near the word onset."""
    if not words or not speech:
        raise ValueError("Both timed words and detected speech are required.")
    if not math.isfinite(offset):
        raise ValueError("Transcript offset must be finite.")
    ends = [b for a, b in speech]
    corrected = []
    stats = dict(collapsed=0, shortened=0, unconfirmed=0)
    for w in words:
        a, b = w.start + offset, w.end + offset
        if not (math.isfinite(a) and math.isfinite(b) and -.5 <= a <= b <= duration + .5):
            raise ValueError(f"Word outside source at {a:g}–{b:g}s. Check video and offset.")
        a = min(max(a, 0), duration - .001)
        b = min(max(a, b), duration)
        i = bisect_right(ends, a)
        if i >= len(speech) or speech[i][0] > b + .12:
            stats["unconfirmed"] += 1
        elif b - a >= 1.2 and speech[i][0] <= a + .25:
            # A later voice in the gap is protected independently by the VAD.
            stop = max(a + .12, ends[i])
            if b - stop >= .35:
                b = stop
                stats["shortened"] += 1
        if b <= a:
            stats["collapsed"] += 1
            b = min(duration, a + .08)
        corrected.append(replace(w, start=round(a, 6), end=round(b, 6)))

    # Split coincident starts in original token order, including the next timed
    # token when several Gemini annotations share exactly the same timestamp.
    i = 0
    while i < len(corrected):
        j = i + 1
        start = corrected[i].start
        while j < len(corrected) and corrected[j].start == start:
            j += 1
        if j > i + 1:
            stop = max(w.end for w in corrected[i:j])
            if j < len(corrected):
                stop = min(stop, corrected[j].start)
            step = (stop - start) / (j - i)
            for k in range(i, j):
                corrected[k] = replace(corrected[k], start=start + step * (k-i),
                                       end=start + step * (k-i+1))
        i = j
    return corrected, stats


def silence_cuts(words: list[WordTiming], speech: list, frames: int, fps: Fraction,
                 min_silence: float, padding: float) -> list[dict]:
    """Cut only the intersection of non-speech and gaps in the corrected words."""
    if not (math.isfinite(min_silence) and math.isfinite(padding)
            and min_silence > 0 and padding >= 0):
        raise ValueError("Silence must be positive and padding nonnegative.")
    if not words or not speech:
        raise ValueError("Cannot detect pauses without words and speech.")
    duration = float(frames / fps)
    protected = [(w.start, w.end) for w in words] + [(a, b) for a, b in speech]
    cuts = []
    cursor = 0.0
    for start, end in sorted(protected) + [(duration, duration)]:
        if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start <= end:
            raise ValueError("Invalid protected interval.")
        if start - cursor >= min_silence - 1e-9:
            # Snap inwards so rounding cannot eat the requested speech padding.
            left = math.ceil((cursor + padding) * fps - 1e-8) if cursor else 0
            right = math.floor((start - padding) * fps + 1e-8) if start < duration else frames
            if right > left:
                cuts.append(dict(id=f"cut_{len(cuts)+1:04d}", reason="silence",
                                 start_frame=left, end_frame=right, enabled=True))
        cursor = max(cursor, end)
    return cuts


def timeline_segments(data, cuts=None):
    return keep_segments(data["source"]["frames"], data["cuts"] if cuts is None else cuts,
                         data.get("settings", {}).get("silence_speed", 0))


def keep_segments(frames: int, cuts: list[dict], silence_speed=0) -> list[Keep]:
    """Sweep edit boundaries. Removing speech takes priority over accelerating a gap."""
    if type(silence_speed) not in (int, float) or not (silence_speed == 0 or 1 <= silence_speed <= 32):
        raise ValueError("Use 0 to remove silence or a speed from 1× to 32×.")
    if type(frames) is not int or frames <= 0:
        raise ValueError("Invalid frame count.")
    seen = set()
    events = {0: [0, 0], frames: [0, 0]}
    for cut in cuts:
        a, b = cut["start_frame"], cut["end_frame"]
        if (type(a) is not int or type(b) is not int or not 0 <= a < b <= frames
                or type(cut["enabled"]) is not bool or not isinstance(cut["id"], str)
                or not cut["id"] or cut["id"] in seen):
            raise ValueError(f"Invalid or duplicate cut: {cut!r}")
        seen.add(cut["id"])
        if cut["enabled"]:
            kind = int(bool(silence_speed) and cut.get("reason") == "silence")
            events.setdefault(a, [0, 0])[kind] += 1
            events.setdefault(b, [0, 0])[kind] -= 1
    spans = []
    removed = accelerated = cursor = 0
    for boundary, (dr, da) in sorted(events.items()):
        if cursor < boundary and not removed:
            speed = silence_speed if accelerated else 1
            if spans and spans[-1][1:] == (cursor, speed):
                spans[-1] = (spans[-1][0], boundary, speed)
            else:
                spans.append((cursor, boundary, speed))
        removed += dr
        accelerated += da
        cursor = boundary
    result = []
    output = 0
    for a, b, speed in spans:
        length = max(1, round((b - a) / speed)) if speed > 1 else None
        segment = Keep(a, b, output, length if length != b - a else None)
        result.append(segment)
        output += segment.length
    if not result:
        raise ValueError("These cuts remove the entire recording.")
    return result


def remap_words(words: list[WordTiming], keeps: list[Keep], fps: Fraction) -> list[WordTiming]:
    """Map endpoints onto the joined timeline. Deleted time collapses to a point."""
    starts = [float(k.start / fps) for k in keeps]

    def position(t: float) -> float:
        i = bisect_right(starts, t) - 1
        if i < 0:
            return 0.
        k = keeps[i]
        return round(float(k.output / fps) + min((t - starts[i]) / k.rate, float(k.length / fps)), 6)

    mapped = []
    for w in words:
        a, b = position(w.start), position(w.end)
        if b > a:
            mapped.append(replace(w, start=a, end=b))
    return mapped

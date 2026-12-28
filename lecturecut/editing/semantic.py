"""Apply cached sentence probabilities to the original video clock."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from fractions import Fraction

from lecturecut.gemini.decisions import MODEL, sentences
from lecturecut.editing.timeline import timeline_segments


def is_semantic(cut: dict) -> bool:
    return cut.get("kind") == "semantic"


def check_threshold(value: float) -> None:
    if not 0 <= value <= 1:
        raise ValueError("Semantic threshold must be between 0 and 1.")


def should_cut(cut: dict, settings: dict) -> bool:
    if not settings["enabled"]:
        return False
    override = cut.get("manual_override")
    if override is not None:
        return override
    return not cut.get("review") and cut["probability"] >= settings["threshold"]


def interval(words: list[dict], i: int, j: int, fps: Fraction, frames: int,
             speech: list, ends: list, silence_starts: list, silence_ends: list) -> tuple[int, int]:
    """Include nearby speech edges and a short margin, stopping at adjacent words."""
    first, last = words[i]["start"], words[j-1]["end"]
    left = math.ceil(words[i-1]["end"] * fps - 1e-8) if i else 0
    right = math.floor(words[j]["start"] * fps + 1e-8) if j < len(words) else frames
    if i and words[i-1]["end"] == first:
        left = round(first * fps)
    if j < len(words) and words[j]["start"] == last:
        right = round(last * fps)
    # A very short filler often outlasts its word annotation. Follow a nearby
    # Silero edge only when that speech actually overlaps the target word.
    for point in (first, last - .001):
        index = bisect_right(ends, point)
        if index < len(speech):
            a, b = speech[index]
            if a <= point < b:
                if 0 < first - a <= .4:
                    first = a
                if 0 < b - last <= .4:
                    last = b
    start = max(left, math.floor((first - .06) * fps))
    end = min(right, math.ceil((last + .06) * fps))

    def quiet(a: int, b: int) -> bool:
        index = bisect_right(ends, float(a / fps))
        return bool(speech) and (index == len(speech) or speech[index][0] >= float(b / fps))

    # If a removed filler sat next to a silence cut, don't flash the few
    # frames of silent padding that were reserved for this word.
    prev = bisect_right(silence_ends, start) - 1
    after = bisect_left(silence_starts, end)
    if prev >= 0:
        a = silence_ends[prev]
        if left <= a and start - a <= .2 * fps and quiet(a, start):
            start = a
    if after < len(silence_starts):
        b = silence_starts[after]
        if b <= right and b - end <= .2 * fps and quiet(end, b):
            end = b
    return start, end


def apply_scores(data: dict, cache: dict, threshold: float, *, speech: list | None = None) -> None:
    """Replace only the semantic layer. Preserve user decisions by source word range."""
    check_threshold(threshold)
    info = data["source"]
    fps = Fraction(info["fps"])
    words = data["words"]
    lines = sentences(words)
    if (cache["key"]["model"] != MODEL or cache["key"]["transcript_sha256"] != data["transcript_sha256"]
            or cache["sentences"] != lines):
        raise ValueError("Semantic scores do not belong to this timeline.")
    previous = {(c["word_start"], c["word_end"]): c.get("manual_override")
                for c in data["cuts"] if is_semantic(c)}
    speech = speech or []
    ends = [b for a, b in speech]
    settings = dict(enabled=True, threshold=threshold, model=MODEL, vad_aligned=bool(speech),
                    prompt_sha256=cache["key"]["prompt_sha256"])
    cuts = [c for c in data["cuts"] if not is_semantic(c)]
    silence_starts = sorted(c["start_frame"] for c in cuts if c["reason"] == "silence")
    silence_ends = sorted(c["end_frame"] for c in cuts if c["reason"] == "silence")
    skipped = []
    for row in lines:
        answer = cache["answers"][row["id"]]
        i, j = row["word_start"], row["word_end"]
        start, end = interval(words, i, j, fps, info["frames"], speech, ends,
                              silence_starts, silence_ends)
        if end <= start:
            skipped.append(row["id"])
            continue
        # Don't automatically erase untranscribed activity inside long pauses
        # or rely on collapsed, sub-syllable annotations for a jump cut.
        review = None
        if words[j-1]["end"] - words[i]["start"] < .16 - 1e-8:
            review = "very short timing"
        elif any(words[k]["start"] - words[k-1]["end"] >= 1.2 for k in range(i+1, j)):
            review = "internal pause"
        probs = answer["probabilities"]
        reason = max((key for key in probs if key.startswith("cut_")), key=probs.get)
        cut = dict(id="sem_" + row["id"], kind="semantic", reason=reason,
                   start_frame=start, end_frame=end, word_start=i, word_end=j,
                   probability=answer["cut_probability"], choice=answer["choice"],
                   manual_override=previous.get((i, j)), review=review)
        cut["enabled"] = should_cut(cut, settings)
        cuts.append(cut)
    settings["unavailable"] = skipped
    timeline_segments(data, cuts)
    data.update(semantic=settings, cuts=cuts)


def retained_words(data: dict) -> list[dict]:
    """Remove selected tokens explicitly, even if a frame edge leaves a partial word."""
    removed = set()
    for cut in data["cuts"]:
        if is_semantic(cut) and cut["enabled"]:
            removed.update(range(cut["word_start"], cut["word_end"]))
    return [word for i, word in enumerate(data["words"]) if i not in removed]


def summary(data: dict) -> str:
    settings = data["semantic"]
    info = data["source"]
    fps = Fraction(info["fps"])
    base = [c for c in data["cuts"] if not is_semantic(c)]
    layer = [c for c in data["cuts"] if is_semantic(c)]
    active = sum(c["enabled"] for c in layer)
    review = sum(bool(c["review"]) and c["manual_override"] is None
                 and c["probability"] >= settings["threshold"] for c in layer)
    before = sum(k.length for k in timeline_segments(data, base))
    after = sum(k.length for k in timeline_segments(data))
    state = "on" if settings["enabled"] else "off"
    return (f"AI speech cuts {state} at {settings['threshold']:g}. {active} active, "
            f"{review} for review, {len(settings['unavailable'])} without a frame. "
            f"Additional time removed: {float((before - after)/fps):.3f}s.")

"""Reversible desktop edits and the two clocks used for live libmpv playback."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
from itertools import groupby
from pathlib import Path

from lecturecut.media import save_json, sha256
from lecturecut.editing.semantic import check_threshold, is_semantic, should_cut
from lecturecut.editing.timeline import load_timeline, timeline_segments


@dataclass(frozen=True)
class Skip:
    start: float
    end: float
    position: float
    ids: tuple[str, ...]


def merge_silence_rows(rows, speed):
    """Group neighboring transcript rows without treating intervening audio as silence."""
    for (silence, active), run in groupby(rows, lambda r: (r["silence"], r["active"])):
        if not silence:
            yield from run
            continue
        pauses = list(run)
        if len(pauses) == 1:
            yield pauses[0]
            continue
        seconds = sum(r["end"] - r["start"] for r in pauses)
        action = (f"at {speed:g}×" if speed else "removed") if active else "restored"
        yield dict(pauses[0], ids=tuple(r["id"] for r in pauses),
                   end=pauses[-1]["end"], edited_end=pauses[-1]["edited_end"],
                   label=f"{len(pauses)} pauses {action}   ·   {seconds:.1f}s")


class PreviewMap:
    """Translate times across the same half-open frame ranges used by the renderer."""

    def __init__(self, data: dict):
        source = data["source"]
        self.fps = Fraction(source["fps"])
        self.original = float(source["frames"] / self.fps)
        self.silence_speed = data.get("settings", {}).get("silence_speed", 0)
        self.keeps = timeline_segments(data)
        self.duration = float(sum(k.length for k in self.keeps) / self.fps)
        self.starts = [float(k.start / self.fps) for k in self.keeps]
        self.outputs = [float(k.output / self.fps) for k in self.keeps]
        # mpv reports the EDL clock before playback speed is applied.
        self.media_starts = []
        self.ranges = []
        frames = 0
        for k in self.keeps:
            self.media_starts.append(float(frames / self.fps))
            frames += k.end - k.start
            if self.ranges and self.ranges[-1][1] == k.start:
                self.ranges[-1] = (self.ranges[-1][0], k.end)
            else:
                self.ranges.append((k.start, k.end))
        self.skips = []
        # A jump may cross multiple overlapping silence and semantic cuts.
        active = sorted((c["start_frame"], c["end_frame"], c["id"])
                        for c in data["cuts"] if c["enabled"]
                        and not (self.silence_speed and c.get("reason") == "silence"))
        i = 0
        while i < len(active):
            start, end, key = active[i]
            i += 1
            ids = [key]
            while i < len(active) and active[i][0] <= end:
                end = max(end, active[i][1])
                ids.append(active[i][2])
                i += 1
            a, b = float(start / self.fps), float(end / self.fps)
            self.skips.append(Skip(a, b, self.edited_time(a), tuple(ids)))
        self.jumps = [s.position for s in self.skips]

    def source_time(self, edited: float) -> float:
        t = min(self.duration, max(0., edited))
        i = bisect_right(self.outputs, t + 1e-8) - 1
        return self.starts[i] + max(0., t - self.outputs[i]) * self.keeps[i].rate

    def media_time(self, edited):
        i = max(0, bisect_right(self.outputs, edited + 1e-8) - 1)
        return self.media_starts[i] + (edited - self.outputs[i]) * self.keeps[i].rate

    def from_media(self, t):
        i = max(0, bisect_right(self.media_starts, t + 1e-8) - 1)
        return self.outputs[i] + (t - self.media_starts[i]) / self.keeps[i].rate

    def playback_window(self, edited):
        """Return the preview rate and its exclusive end on the edited clock."""
        i = max(0, bisect_right(self.outputs, edited + 1e-8) - 1)
        end = self.outputs[i+1] if i+1 < len(self.outputs) else self.duration
        return self.keeps[i].rate, end

    def edited_time(self, source: float) -> float:
        i = bisect_right(self.starts, source) - 1
        if i < 0:
            return 0.
        return min(self.outputs[i] + (source - self.starts[i]) / self.keeps[i].rate,
                   self.outputs[i+1] if i+1 < len(self.keeps) else self.duration)

    def crossed(self, previous: float, current: float) -> Skip | None:
        """Only call for continuous forward playback, never for a seek."""
        i = bisect_right(self.jumps, current + 1e-8) - 1
        if i >= 0 and previous < self.jumps[i]:
            return self.skips[i]
        return None

    def edl(self, source: Path) -> str:
        # mpv's length prefix counts UTF-8 bytes, including any commas or semicolons.
        path = source.resolve().as_posix()
        name = f"%{len(path.encode('utf-8'))}%{path}"
        return "edl://" + ";".join(
            f"{name},{float(a/self.fps):.9f},{float((b-a)/self.fps):.9f}"
            for a, b in self.ranges
        )


class ReviewSession:
    """Only explicit saves write to disk. Undo records decisions, never media or words."""

    def __init__(self, path: Path):
        self.path = path.resolve()
        if self.path.name.casefold() == "project.json":
            project = load_timeline(self.path)
            if project.get("stage") == "edited":
                self.path = self.path.with_name("timeline.json")
        self.digest = sha256(self.path)
        self.data = load_timeline(self.path)
        self.source = (self.path.parent / self.data["source"]["path"]).resolve()
        if self.data.get("stage") == "slides" and not self.source.is_file():
            # A manually filed video may have lost a trailing dot in its stem.
            # Keep opening read-only and require the original checksum below.
            for name in (self.source.name, self.source.stem.rstrip(". ") + self.source.suffix):
                local = self.path.parent / name
                if local.is_file():
                    self.source = local
                    self.data["source"]["path"] = name
                    break
        if not self.source.is_file() or sha256(self.source) != self.data["source"]["sha256"]:
            raise ValueError(f"Original video missing or changed. Check source.path in {self.path.name}.")
        self.cuts = {c["id"]: c for c in self.data["cuts"]}
        self.settings = self.data.get("semantic")
        self.clock = PreviewMap(self.data)
        self.undo_stack = []
        self.redo_stack = []
        self.saved = self.snapshot()

    def snapshot(self):
        options = None if self.settings is None else (self.settings["enabled"], self.settings["threshold"])
        return options, self.clock.silence_speed, tuple(c.get("manual_override") if is_semantic(c) else c["enabled"]
                              for c in self.cuts.values())

    @property
    def dirty(self):
        return self.snapshot() != self.saved

    def _apply(self, state):
        options, speed, flags = state
        if speed or "silence_speed" in self.data.get("settings", {}):
            self.data.setdefault("settings", {})["silence_speed"] = speed
        if options is not None:
            self.settings.update(enabled=options[0], threshold=options[1])
        for cut, flag in zip(self.cuts.values(), flags):
            if is_semantic(cut):
                cut["manual_override"] = flag
                cut["enabled"] = should_cut(cut, self.settings)
            else:
                cut["enabled"] = flag
        self.clock = PreviewMap(self.data)

    def change(self, ids=(), override=None, *, threshold=None, enabled=None, silence_speed=None):
        old = self.snapshot()
        options, speed, flags = old
        if silence_speed is not None:
            speed = silence_speed
        if options is None and (threshold is not None or enabled is not None):
            raise ValueError("This timeline has no semantic scores.")
        if threshold is not None:
            check_threshold(threshold)
            options = (options[0], threshold)
        if enabled is not None:
            options = (enabled, options[1])
        selected = set(ids)
        if selected - self.cuts.keys():
            raise ValueError("Unknown cut.")
        if override is None and any(not is_semantic(self.cuts[k]) for k in ids):
            raise ValueError("Only semantic decisions can be reset to automatic.")
        state = options, speed, tuple(override if key in selected else flag
                               for key, flag in zip(self.cuts, flags))
        if state == old:
            return False
        try:
            self._apply(state)
        except ValueError:
            self._apply(old)
            raise
        self.undo_stack.append(old)
        del self.undo_stack[:-100]
        self.redo_stack.clear()
        return True

    def history(self, redo=False):
        past, future = (self.redo_stack, self.undo_stack) if redo else (self.undo_stack, self.redo_stack)
        if past:
            future.append(self.snapshot())
            self._apply(past.pop())

    def save(self):
        if sha256(self.path) != self.digest:
            raise ValueError("Timeline changed outside the player. Reopen it before saving to avoid losing edits.")
        save_json(self.path, self.data)
        self.digest = sha256(self.path)
        self.saved = self.snapshot()

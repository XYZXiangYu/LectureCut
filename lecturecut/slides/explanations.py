"""Lossless transcript assignments. All ranges index the original timed words."""

from __future__ import annotations

import hashlib
import json
import math
from bisect import bisect_right
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from lecturecut.slides.slides import LocalHistory, Page, at, relative
from lecturecut.subtitles.subtitle_builder import extract_words


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def visual_id(slides):
    # Relinking a byte-identical PDF or changing its position in the picker is harmless.
    ranges = sorted((d.id, d.first, d.last) for d in slides.decks)
    return digest([ranges, [asdict(v) for v in slides.visits]])


def available(slides, page):
    return page is None or any(d.id == page.deck and d.first <= page.number <= d.last
                               for d in slides.decks)


def read_transcript(path, video_id):
    """Use a matching LectureCut timeline or an explicitly chosen timed transcript."""
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(data, dict) and "source" in data and "words" in data:
        if Path(path).name.casefold() == "project.json" and data.get("stage") == "edited":
            # Use the same corrected word times as the player's Open command.
            timeline = Path(path).with_name("timeline.json")
            if timeline.exists():
                data = json.loads(timeline.read_text(encoding="utf-8-sig"))
        if data["source"].get("sha256") != video_id:
            raise ValueError("This transcript belongs to a different recording.")
        return data["words"]
    return [asdict(word) for word in extract_words(data)]


def validate_words(words, duration):
    if not words:
        raise ValueError("A transcript with word timestamps is required.")
    last = 0.
    for i, word in enumerate(words):
        a, b = word["start"], word["end"]
        if (not isinstance(word["text"], str) or not word["text"].strip()
                or type(a) not in (int, float) or type(b) not in (int, float)
                or not math.isfinite(a) or not math.isfinite(b) or not last <= a <= b <= duration + .5):
            raise ValueError(f"Check word {i + 1} and its timing against this recording.")
        last = a


def visible_pages(words, visits, start, end):
    """All visual visits that intersect the spoken passage, in presentation order."""
    a = words[start]["start"]
    b = max(w["end"] for w in words[start:end])
    i = at(visits, a)
    result = []
    while i < len(visits) and (not result or visits[i].start < b):
        if not result or visits[i].page != result[-1]:
            result.append(visits[i].page)
        i += 1
    return tuple(result)


@dataclass(frozen=True)
class Passage:
    start: int               # inclusive original word index
    end: int                 # exclusive original word index
    page: Page | None        # None is general discussion / unassigned
    related: tuple[Page, ...] = ()
    reason: str = ""
    review: bool = False
    manual: bool = False

    def confirmed(self):
        return replace(self, manual=True, review=False, reason="Confirmed by hand")


@dataclass(frozen=True)
class Explanations:
    passages: tuple[Passage, ...] = ()
    visual: str = ""
    timing: str = ""

    def validate(self, word_count):
        if not isinstance(self.visual, str) or not isinstance(self.timing, str):
            raise ValueError("Invalid explanation source.")
        pos = 0
        for p in self.passages:
            if (type(p.start) is not int or type(p.end) is not int or p.start != pos
                    or p.end <= pos or not isinstance(p.reason, str)
                    or type(p.review) is not bool or type(p.manual) is not bool or (p.review and p.manual)):
                raise ValueError("Invalid explanation interval.")
            pages = p.related if p.page is None else (p.page,) + p.related
            if (len(set(pages)) != len(pages) or any(
                    not isinstance(page, Page) or not isinstance(page.deck, str) or not page.deck
                    or type(page.number) is not int or page.number < 1 for page in pages)):
                raise ValueError("Invalid or duplicate explanation page.")
            pos = p.end
        if pos != word_count and (self.passages or self.visual or self.timing):
            raise ValueError("The explanations do not cover the transcript exactly once.")

    def check_locks(self, slides):
        for p in self.passages:
            if p.manual and not all(available(slides, page) for page in (p.page, *p.related)):
                raise ValueError("A confirmed explanation uses an unavailable page. "
                                 "Restore the PDF range, reassign it or unlock it first.")

    def index(self, word):
        return max(0, bisect_right(self.passages, word, key=lambda p: p.start) - 1)

    def _edit(self, i, count, *items):
        return replace(self, passages=self.passages[:i] + items + self.passages[i+count:])

    def assign(self, i, page, related=()):
        updated = replace(self.passages[i], page=page, related=tuple(related))
        return self._edit(i, 1, updated.confirmed())

    def unlock(self, i):
        p = replace(self.passages[i], manual=False, review=True, reason="Unlocked for rematching")
        return self._edit(i, 1, p)

    def split(self, i, word):
        p = self.passages[i].confirmed()
        if not p.start < word < p.end:
            raise ValueError("Choose a word inside the passage.")
        return self._edit(i, 1, replace(p, end=word), replace(p, start=word))

    def boundary(self, i, word):
        """Move the boundary between passages i and i+1, keeping both assignments."""
        left, right = self.passages[i:i+2]
        if not left.start < word < right.end:
            raise ValueError("Leave at least one word on each side.")
        return self._edit(i, 2, replace(left.confirmed(), end=word), replace(right.confirmed(), start=word))


class ExplanationTrack(LocalHistory):
    """Only save indices, references and decisions. Never rewrite the source words."""

    def __init__(self, slides, words, *, link=None):
        super().__init__(slides.folder / "explanations.json", "Explanation alignment")
        self.slides = slides
        self.alignment = Explanations()
        data = json.loads(self.path.read_text(encoding="utf-8")) if self.digest else None
        if self.digest and (not isinstance(data, dict) or data.get("version") != 1
                            or data.get("video_sha256") != slides.video_id):
            raise ValueError("This explanation file belongs to another project or version.")
        self.link = None
        self.link_id = None
        if not words:
            if link is not None:
                self.link = relative(Path(link).resolve(), self.folder)
            elif data:
                self.link = data.get("transcript")
            if self.link:
                path = self.folder / self.link
                words = read_transcript(path, slides.video_id)
                self.link_id = digest(words)
        if words or data is not None or self.link:
            validate_words(words, slides.duration)
        self.words = words
        self.starts = [w["start"] for w in words]
        # Corrected timing after a transcript-to-edit upgrade can move a word but
        # must not silently move a locked assignment onto different text.
        self.words_id = digest([(w["text"], w.get("speaker")) for w in words])
        self.timing = digest([(w["start"], w["end"]) for w in words])
        if data is not None:
            if self.words_id != data["words_sha256"]:
                raise ValueError("Transcript text or speaker order changed. Restore the original "
                                 "transcript or move explanations.json aside before matching again.")
            items = []
            for item in data["passages"]:
                if item["page"] is not None:
                    item["page"] = Page(**item["page"])
                item["related"] = tuple(Page(**page) for page in item["related"])
                items.append(Passage(**item))
            self.alignment = Explanations(tuple(items), data["visual"], data["timing"])
            self.alignment.validate(len(words))
        if link is not None:
            self._save(self.alignment)

    @property
    def stale(self):
        state = self.alignment
        return bool(state.passages and (state.timing != self.timing
                                       or state.visual != visual_id(self.slides.alignment)))

    def at_time(self, t):
        return self.alignment.index(bisect_right(self.starts, t + 1e-8) - 1)

    def times(self, p):
        return self.starts[p.start], max(w["end"] for w in self.words[p.start:p.end])

    def text(self, p):
        return " ".join(w["text"] for w in self.words[p.start:p.end])

    def page_text(self, page):
        """One verbatim transcript per page, keeping later returns in order."""
        groups = []
        prior = None
        for p in self.alignment.passages:
            if p.page != page:
                continue
            # A hand-moved boundary can put two speakers in one passage.
            for i in range(p.start, p.end):
                word = self.words[i]
                speaker = word.get("speaker")
                if (prior is None or prior+1 != i or speaker != self.words[prior].get("speaker")
                        or word["start"] - self.words[prior]["end"] > 3):
                    groups.append([f"{speaker} —"] if speaker not in (None, "") else [])
                groups[-1].append(word["text"])
                prior = i
        return "\n\n".join(" ".join(parts) for parts in groups)

    def _save(self, alignment):
        alignment.validate(len(self.words))
        self.slides.check_current()
        if self.link and digest(read_transcript(self.folder / self.link, self.slides.video_id)) != self.link_id:
            raise ValueError("The linked transcript changed. Reopen the project.")
        data = dict(version=1, video_sha256=self.slides.video_id, words_sha256=self.words_id,
                    transcript=self.link, **asdict(alignment))
        self._commit(alignment, data)

    def accept(self, result):
        self.check_current()
        self.slides.check_current()
        if result.visual != visual_id(self.slides.alignment) or result.timing != self.timing:
            raise ValueError("Slide assignments or word times changed while matching. Run the match again.")
        result.check_locks(self.slides.alignment)
        self.change(result)

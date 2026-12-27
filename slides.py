"""Slide projects and reversible, source-time slide visits. No network or transcription."""

from __future__ import annotations

import json
import math
import os
import threading
from bisect import bisect_right
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from media import save_json, sha256, video_info

# PDFium is not thread-safe, even across documents. Return only owned pixels to Qt.
_pdf_lock = threading.Lock()


def pdfium():
    try:
        import pypdfium2
    except ImportError as exc:
        raise RuntimeError("Run setup_player.ps1 to install PDF support.") from exc
    return pypdfium2


def relative(path, folder):
    try:
        return Path(os.path.relpath(path, folder)).as_posix()
    except ValueError:  # different Windows drives
        return path.as_posix()


@dataclass(frozen=True)
class Deck:
    path: str
    id: str
    count: int
    first: int
    last: int

    @classmethod
    def read(cls, path, folder):
        path = Path(path).resolve()
        with _pdf_lock, pdfium().PdfDocument(path) as doc:
            count = len(doc)
        if not count:
            raise ValueError(f"{path.name} has no pages.")
        return cls(relative(path, folder), sha256(path), count, 1, count)

    def verify(self, folder):
        path = folder / self.path
        if not path.is_file() or sha256(path) != self.id:
            raise ValueError(f"{path.name} is missing or changed. Add the matching PDF again to relink it.")
        return path


def render_page(path, number, size, gray=False):
    """Render a one-based PDF page, limiting the long dimension in pixels."""
    with _pdf_lock, pdfium().PdfDocument(path) as doc:
        page = doc[number - 1]
        try:
            w, h = page.get_size()
            if not min(w, h) > 0 or not math.isfinite(w + h):
                raise ValueError("Invalid PDF page size.")
            bitmap = page.render(scale=size / max(w, h), grayscale=gray)
            try:
                pixels = bitmap.to_numpy().copy()
                return pixels.reshape(pixels.shape[:2]) if gray else pixels
            finally:
                bitmap.close()
        finally:
            page.close()


@lru_cache(maxsize=1024)
def page_text(path, checksum, number):
    """Cache the text layer in memory, keyed by the verified PDF and page."""
    with _pdf_lock, pdfium().PdfDocument(path) as doc:
        page = doc[number - 1]
        try:
            text = page.get_textpage()
            try:
                return text.get_text_bounded()
            finally:
                text.close()
        finally:
            page.close()


@dataclass(frozen=True)
class Page:
    deck: str
    number: int


def _text_rectangles(text):
    """Some PDF generators draw separate glyphs. Coalesce only glyph-only pages."""
    rects = [text.get_rect(i) for i in range(min(512, text.count_rects()))]
    items = [(b, " ".join(text.get_text_bounded(*b).split())) for b in rects]
    if len(items) < 4 or any(len(label) > 2 for _, label in items):
        return items
    lines = []
    for left, bottom, right, top in rects:
        if lines:
            x1, y1, x2, y2 = lines[-1]
            height = max(y2-y1, top-bottom)
            if (min(y2, top)-max(y1, bottom) > height*.25 and
                    x2-height*.4 <= left <= x2+height*.8):
                lines[-1] = (x1, min(bottom, y1), max(x2, right), max(top, y2))
                continue
        lines.append((left, bottom, right, top))
    return [(b, " ".join(text.get_text_bounded(*b).split())) for b in lines]


@lru_cache(maxsize=256)
def page_elements(path, checksum, number):
    """PDF text and image anchors in thousandths of the displayed page from top left."""
    pdf = pdfium()
    with _pdf_lock, pdf.PdfDocument(path) as doc:
        page = doc[number - 1]
        try:
            w, h = page.get_size()
            bitmap = page.render(scale=1024/max(w, h))
            try:
                coordinates = bitmap.get_posconv(page)

                def box(bounds):
                    x1, y1, x2, y2 = bounds
                    x1, y1 = coordinates.to_bitmap(x1, y1)
                    x2, y2 = coordinates.to_bitmap(x2, y2)
                    left, right = sorted((x1, x2))
                    top, bottom = sorted((y1, y2))
                    return tuple(max(0, min(1000, round(1000*x/size))) for x, size in
                                 ((left, bitmap.width), (top, bitmap.height),
                                  (right, bitmap.width), (bottom, bitmap.height)))

                blocks = []
                text = page.get_textpage()
                try:
                    full = text.get_text_bounded()
                    for bounds, label in _text_rectangles(text):
                        if label:
                            blocks.append(("T", box(bounds), label))
                finally:
                    text.close()
                for obj in page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE], max_depth=1):
                    rect = box(obj.get_bounds())
                    if rect[2]-rect[0] >= 40 and rect[3]-rect[1] >= 40:
                        blocks.append(("I", rect, "Image"))
                ordered = sorted(set(blocks), key=lambda item: (item[1][1], item[1][0], item[2]))
                return full, tuple((f"{kind}{i}", rect, label)
                                   for i, (kind, rect, label) in enumerate(ordered, 1)
                                   if rect[0] < rect[2] and rect[1] < rect[3])
            finally:
                bitmap.close()
        finally:
            page.close()


@dataclass(frozen=True)
class Visit:
    start: float
    end: float
    page: Page | None
    score: float = 0.0      # Visual similarity, not a probability.
    review: str = ""
    manual: bool = False


def at(visits, seconds):
    return max(0, bisect_right(visits, seconds + 1e-8, key=lambda v: v.start) - 1)


def overlay(visits, pin):
    """Replace exactly one original-clock interval, retaining both neighboring tails."""
    result = []
    for v in visits:
        if v.end <= pin.start or v.start >= pin.end:
            result.append(v)
            continue
        if v.start < pin.start:
            result.append(replace(v, end=pin.start))
        if v.start <= pin.start < v.end:
            result.append(pin)
        if v.end > pin.end:
            result.append(replace(v, start=pin.end))
    return result


@dataclass(frozen=True)
class Alignment:
    decks: tuple[Deck, ...]
    visits: tuple[Visit, ...]
    crop: tuple[float, ...] = ()  # normalized left, top, right, bottom or auto
    scanned: bool = False

    def validate(self, duration):
        if type(self.scanned) is not bool or not math.isfinite(duration) or duration <= 0:
            raise ValueError("Invalid slide timeline.")
        ids = {d.id: d for d in self.decks}
        if len(ids) != len(self.decks):
            raise ValueError("The same PDF was selected twice.")
        for d in self.decks:
            if not (isinstance(d.path, str) and d.path and isinstance(d.id, str) and d.id
                    and all(type(i) is int for i in (d.first, d.last, d.count))
                    and 1 <= d.first <= d.last <= d.count):
                raise ValueError("Invalid PDF or page range.")
        if self.crop:
            x, y, right, bottom = self.crop
            if not (0 <= x < right <= 1 and 0 <= y < bottom <= 1):
                raise ValueError("Invalid presentation area.")
        end = 0
        for v in self.visits:
            if (v.start != end or not v.end > v.start or not 0 <= v.score <= 1
                    or not isinstance(v.review, str) or type(v.manual) is not bool):
                raise ValueError("Invalid slide interval.")
            if v.page is not None:
                deck = ids.get(v.page.deck)
                if (not deck or type(v.page.number) is not int
                        or not deck.first <= v.page.number <= deck.last):
                    raise ValueError("Slide outside the selected PDF pages.")
            end = v.end
        if end != duration:
            raise ValueError("Slide intervals do not cover the original recording.")

    def configure(self, decks, crop=()):
        """Keep valid visits when adding or relinking a deck, never retarget by ordinal."""
        decks = tuple(decks)
        ids = {d.id: d for d in decks}
        visits = []
        for v in self.visits:
            if v.page:
                d = ids.get(v.page.deck)
                if not d or not d.first <= v.page.number <= d.last:
                    if v.manual:
                        raise ValueError("A confirmed slide uses this PDF range. Unlock it before removing it.")
                    v = Visit(v.start, v.end, None, review="PDF removed")
            visits.append(v)
        return replace(self, decks=decks, visits=tuple(visits), crop=tuple(crop))

    def assign(self, seconds, page, *, whole=False):
        current = self.visits[at(self.visits, seconds)]
        start = current.start if whole else min(max(current.start, seconds), current.end)
        if start >= current.end:
            raise ValueError("Seek before the end of the video to set a slide.")
        pin = Visit(start, current.end, page, manual=True)
        return replace(self, visits=tuple(overlay(self.visits, pin)))

    def unlock(self, seconds):
        i = at(self.visits, seconds)
        v = replace(self.visits[i], manual=False, review="Unlocked")
        return replace(self, visits=self.visits[:i] + (v,) + self.visits[i+1:])

    def matched(self, detected):
        visits = list(detected)
        for v in self.visits:
            if v.manual:
                # Before the first scan, users know a page's start but the next
                # change is unknown. Don't let one early marker mask the lecture.
                if not self.scanned:
                    boundary = detected[at(detected, v.start)].end
                    v = replace(v, end=min(v.end, boundary))
                visits = overlay(visits, v)
        return replace(self, visits=tuple(visits), scanned=True)


class LocalHistory:
    """Atomic saves and undo for the independent review tracks."""

    def __init__(self, path, name):
        self.path, self.name = Path(path), name
        self.folder = self.path.parent
        self.digest = sha256(self.path) if self.path.is_file() else None
        self.undo, self.redo = [], []

    def check_current(self):
        if (sha256(self.path) if self.path.exists() else None) != self.digest:
            raise ValueError(f"{self.name} changed outside the player. Reopen the project.")

    def _commit(self, alignment, data):
        self.check_current()
        save_json(self.path, data)
        self.digest = sha256(self.path)
        self.alignment = alignment

    def change(self, alignment):
        prior = self.alignment
        if prior != alignment:
            self._save(alignment)
            self.undo.append(prior)
            del self.undo[:-50]
            self.redo.clear()

    def history(self, redo=False):
        past, future = (self.redo, self.undo) if redo else (self.undo, self.redo)
        if past:
            prior = self.alignment
            self._save(past[-1])
            past.pop()
            future.append(prior)


class SlideTrack(LocalHistory):
    """Video page visits. Transcript assignments use their own history."""

    def __init__(self, project, source):
        super().__init__(Path(project).with_name("slide_alignment.json"), "Slide alignment")
        self.project = Path(project)
        self.video_id = source["sha256"]
        self.duration = float(source["frames"] / Fraction(source["fps"]))
        self.alignment = Alignment((), (Visit(0., self.duration, None, review="Unassigned"),))
        if self.digest:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["version"] != 1 or data["video_sha256"] != self.video_id:
                raise ValueError("Incompatible slide alignment or different original video.")
            visits = []
            for item in data["visits"]:
                if item["page"] is not None:
                    item["page"] = Page(**item["page"])
                visits.append(Visit(**item))
            self.alignment = Alignment(tuple(Deck(**d) for d in data["decks"]), tuple(visits),
                                       tuple(data["crop"]), data["scanned"])
            self.alignment.validate(self.duration)

    def _save(self, alignment):
        alignment.validate(self.duration)
        self._commit(alignment, dict(version=1, video_sha256=self.video_id, **asdict(alignment)))


def create_project(video, pdfs, folder):
    """Create a video-only review project. Link the inputs in place."""
    video, folder = Path(video).resolve(), Path(folder).resolve()
    info = video_info(video, allow_silent=True)
    info["path"] = relative(video, folder)
    decks = [Deck.read(path, folder) for path in pdfs]
    if not decks:
        raise ValueError("Choose at least one PDF.")
    path = folder / "project.json"
    if folder.exists() and any(folder.iterdir()):
        raise ValueError("Choose a new or empty project folder.")
    track = SlideTrack(path, info)
    setup = track.alignment.configure(decks)
    setup.validate(track.duration)
    folder.mkdir(parents=True, exist_ok=True)
    track.change(setup)
    save_json(path, dict(version=1, stage="slides", source=info, cuts=[], words=[]))
    return path

"""Index the original word ranges and the verified PDF pages, entirely offline."""

from __future__ import annotations

import base64
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from explanations import ExplanationTrack, digest, read_transcript
from slides import Page, SlideTrack, page_elements, render_page

# Bound output work as well as input. A long page may occupy several packets.
MAX_WORDS, MAX_PASSAGES, MAX_PAGES = 2300, 215, 9
MAX_TEXT = 36_000


def open_track(project):
    from preview import ReviewSession
    session = ReviewSession(Path(project))
    return ExplanationTrack(SlideTrack(session.path, session.data["source"]), session.data["words"])


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Packet:
    name: str
    page: Page | None
    indices: tuple[int, ...]   # zero-based indices into the original explanation track
    words: int
    elements: tuple
    prompt: str
    key: str                   # stable if an unrelated page is edited

    def snapshot(self, track):
        passages = track.alignment.passages
        return dict(page=dict(deck=self.page.deck, number=self.page.number) if self.page else None,
                    signature=self.key, elements=self.elements,
                    ranges=[[passages[i].start, passages[i].end] for i in self.indices])


def slide_image(path, number):
    """Render in memory. Never transmit the source PDF, paths, or video frames."""
    import cv2
    pixels = render_page(path, number, 1024)
    ok, image = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise ValueError(f"Unable to render PDF page {number}.")
    return base64.b64encode(image).decode("ascii")


def _line(words, speakers):
    text = []
    last = None
    for word in words:
        sid = speakers.get(word.get("speaker"))
        if sid and sid != last:
            text.append(f"[{sid}]")
        text.append(word["text"])
        last = sid
    return " ".join(text)


def _header(name, full, elements):
    # PDF encodings often turn glyphs in equation trees into punctuation.
    # Preserve all boxes locally. Give the model readable targets and a page fallback.
    useful = [f"{id_} {label}" for id_, _, label in elements
              if id_.startswith("I") or sum(c.isalnum() for c in label) >= 3]
    anchors = "\n".join(useful[:55])[:2200]
    return (f"SLIDE {name}\nPDF reference only: {full[:2500] or '(no text layer)'}"
            f"\nTarget IDs (or use PAGE):\n{anchors}\n")


def prepare(track):
    """Build per-page packets without changing any source, including ignored edits."""
    if not track.alignment.passages:
        raise ValueError("Match the transcript in Explanations first.")
    if track.stale:
        raise ValueError("Slide visits or word times changed. Rematch explanations first.")
    track.alignment.validate(len(track.words))
    track.check_current()
    track.slides.check_current()
    passages = track.alignment.passages
    by_page = defaultdict(list)
    for i, passage in enumerate(passages):
        by_page[passage.page].append(i)
    decks = track.slides.alignment.decks
    pages = [(Page(d.id, n), f"D{k}P{n}", d) for k, d in enumerate(decks, 1)
             for n in range(d.first, d.last+1) if Page(d.id, n) in by_page]
    if None in by_page:
        pages.append((None, "GENERAL", None))
    if len(pages) != len(by_page):
        raise ValueError("An explanation uses a missing slide. Restore its PDF or rematch first.")
    speakers = dict.fromkeys(w.get("speaker") for w in track.words if w.get("speaker") is not None)
    speakers = {name: f"S{i}" for i, name in enumerate(speakers, 1)} if len(speakers) > 1 else {}
    paths = {}
    packets = []
    for page, base, deck in pages:
        full, elements = "", ()
        if page:
            if deck.id not in paths:
                paths[deck.id] = deck.verify(track.folder)
            full, elements = page_elements(paths[deck.id], deck.id, page.number)
        chunks = [[]]
        size = count = 0
        for i in by_page[page]:
            p = passages[i]
            line = _line(track.words[p.start:p.end], speakers)
            length = len(line.encode("utf-8")) + 16
            if chunks[-1] and (count+p.end-p.start > MAX_WORDS or size+length > MAX_TEXT-6000
                                or len(chunks[-1]) >= MAX_PASSAGES):
                chunks.append([])
                size = count = 0
            chunks[-1].append((i, line))
            count += p.end-p.start
            size += length
        for part, chunk in enumerate(chunks, 1):
            name = base if len(chunks) == 1 else f"{base}_{part}"
            header = _header(name, full, elements)
            lines = [header, f"Numbered source passages for {name} (1..{len(chunk)}):"]
            previous = -1
            ranges = []
            for n, (i, line) in enumerate(chunk, 1):
                p = passages[i]
                if n > 1 and previous+1 != i:
                    lines.append("--- Later return to this slide ---")
                if n == 1 and i:
                    lines.append("Context only, before: " + track.text(passages[i-1])[-240:])
                lines.append(f"{n}{'*' if p.review else ''} | {line}")
                ranges.append([p.start, p.end])
                previous = i
            if previous+1 < len(passages):
                lines.append("Context only, after: " + track.text(passages[previous+1])[:240])
            prompt = "\n".join(lines)
            # A PDF digest identifies the page even when its text layer is empty.
            key = digest([deck.id if deck else None, name, ranges, prompt, elements])
            packets.append(Packet(name, page, tuple(i for i, _ in chunk),
                                  sum(b-a for a, b in ranges), elements, prompt, key))
    if sorted(i for packet in packets for i in packet.indices) != list(range(len(passages))):
        raise ValueError("Source coverage check failed.")
    return tuple(packets)


def pack(packets):
    """Bound visual load, response length and prompt size independently."""
    groups = []
    current = []
    words = passages = size = 0
    for packet in packets:
        length = len(packet.prompt.encode("utf-8"))
        if current and (words+packet.words > MAX_WORDS or passages+len(packet.indices) > MAX_PASSAGES
                        or size+length > MAX_TEXT or len(current) >= MAX_PAGES):
            groups.append(tuple(current))
            current = []
            words = passages = size = 0
        current.append(packet)
        words += packet.words
        passages += len(packet.indices)
        size += length
    if current:
        groups.append(tuple(current))
    return groups


def check_sources(track, packets):
    """Check again immediately before sending data or committing a result."""
    track.check_current()
    track.slides.check_current()
    if track.stale:
        raise ValueError("Slide assignments changed. Reopen notes after rematching.")
    source = track.folder / track.link if track.link else track.slides.project
    if digest(read_transcript(source, track.slides.video_id)) != digest(track.words):
        raise ValueError("The timed transcript changed. Reopen the project.")
    ids = {p.page.deck for p in packets if p.page}
    return {d.id: d.verify(track.folder) for d in track.slides.alignment.decks if d.id in ids}

"""Slide-first reader. Notes never replace the original timed words."""
import json
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QInputDialog, QLabel,
                               QMessageBox, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from lecturecut.media import save_json, sha256
from lecturecut.ui.player_widgets import MINT, button, stamp
from lecturecut.ui.slide_panel import PageView
from lecturecut.slides.slides import Page


@dataclass
class Excerpt:
    first: int
    end: int
    title: str = ""
    summary: str = ""
    bounds: tuple = ()


def saved_notes(track):
    """Read compatible beta notes, preferring reviewed replacements over drafts."""
    path = track.folder / "annotations.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if (data["version"] != 1 or data["video_sha256"] != track.slides.video_id
            or data["words_sha256"] != track.words_id or data["timing"] != track.timing):
        return {}
    notes = {}
    passages = track.alignment.passages
    indices = {(p.page, p.start, p.end): i for i, p in enumerate(passages)}
    for key in data["active"]:
        packet = data["pages"][key]
        page = Page(**packet["page"]) if packet["page"] else None
        boxes = {name: tuple(rect) for name, rect, _ in packet["elements"]}
        ranges = packet["ranges"]
        for item in packet["draft"] + packet["changes"]:
            a, b = item["first"]-1, item["last"]
            if not 0 <= a < b <= len(ranges):
                continue
            ids = [indices.get((page, *span)) for span in ranges[a:b]]
            # Never include unrelated speech between two visits in a replay.
            if None in ids or ids != list(range(ids[0], ids[0]+len(ids))):
                continue
            bounds = boxes.get(item["anchor"], ())
            if len(bounds) != 4 or not all(isinstance(v, int) and 0 <= v <= 1000 for v in bounds):
                bounds = ()
            notes[ids[0]] = Excerpt(ids[0], ids[-1]+1, str(item["title"]), str(item["body"]), bounds)
    return notes


def excerpts(track, notes):
    """Group nearby speech, preserving revisits, speaker changes and note boundaries."""
    groups = {}
    passages = track.alignment.passages
    i = 0
    while i < len(passages):
        p = passages[i]
        part = notes.get(i, Excerpt(i, i+1))
        if i not in notes:
            while part.end < len(passages) and part.end not in notes:
                q = passages[part.end]
                if (q.page != p.page or q.end-p.start > 55
                        or (p.page is None and track.slides.alignment.context_page(track.starts[q.start])
                            != track.slides.alignment.context_page(track.starts[p.start]))
                        or track.words[q.start].get("speaker") != track.words[p.start].get("speaker")
                        or track.starts[q.start] - track.words[q.start-1]["end"] > 4):
                    break
                part.end += 1
        groups.setdefault(p.page, []).append(part)
        i = part.end
    return groups


def label(text, name=""):
    widget = QLabel(text, objectName=name)
    widget.setTextFormat(Qt.PlainText)
    widget.setWordWrap(True)
    widget.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return widget


class StudyPage(PageView):
    pin_selected = Signal(int)
    pin_placed = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.bounds = ()
        self.pins = {}

    def area(self):
        size = self.page.size().scaled(self.size(), Qt.KeepAspectRatio)
        w, h = size.width(), size.height()
        return QRectF((self.width()-w)/2, (self.height()-h)/2, w, h)

    def markers(self):
        area = self.area()
        for i, (x, y) in self.pins.items():
            yield i, QPointF(area.x()+x*area.width(), area.y()+y*area.height())

    def mousePressEvent(self, event):
        if self.page.isNull():
            return
        point = event.position()
        if event.button() == Qt.RightButton and self.area().contains(point):
            area = self.area()
            self.pin_placed.emit((point.x()-area.x())/area.width(), (point.y()-area.y())/area.height())
            return
        for i, center in self.markers():
            if (point-center).manhattanLength() < 18:
                self.pin_selected.emit(i)
                return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.page.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.bounds:
            x, y, r, b = self.bounds
            area = self.area()
            w, h = area.width()/1000, area.height()/1000
            box = QRectF(area.x()+x*w, area.y()+y*h, (r-x)*w, (b-y)*h).adjusted(-4, -4, 4, 4)
            painter.setPen(QPen(QColor("#007d70"), 2))
            painter.setBrush(QColor(34, 214, 174, 48))
            painter.drawRoundedRect(box, 4, 4)
        for i, center in self.markers():
            painter.setPen(QPen(QColor("#362608"), 1.5))
            painter.setBrush(QColor("#ffce78"))
            painter.drawEllipse(center, 12, 12)
            painter.drawText(QRectF(center.x()-12, center.y()-12, 24, 24), Qt.AlignCenter, str(i+1))


class StudyView(QWidget):
    replay = Signal(float, float)
    leave = Signal()

    def __init__(self):
        super().__init__()
        self.setStyleSheet("""
            QFrame#rail {background:#171c24; border-radius:12px;}
            QFrame#entry {background:#202733; border:1px solid #303a47; border-radius:9px;}
            QFrame#entry[active="true"] {background:#1b302f; border-color:#417a71;}
            QLabel#speech {font-size:15px; color:#e0e6ef;}
            QLabel#personal {font-size:15px; color:#ffe2a6;}
            QScrollArea, QScrollArea > QWidget > QWidget {background:transparent; border:none;}
            QPushButton#watch {color:#81ead3; background:#203d39; border:0; font-weight:600;}
            QPushButton#watch:hover {background:#31574e;}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)
        top = QHBoxLayout()
        top.addWidget(label("Study slides", "brand"))
        self.deck = QLabel(objectName="sub")
        self.deck.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(self.deck, 1)
        self.previous = button("", lambda: self.step(-1), "left", "Previous slide   Left")
        self.following = button("", lambda: self.step(1), "right", "Next slide   Right")
        self.pick = QComboBox()
        self.pick.setAccessibleName("All slides")
        self.pick.setMinimumWidth(205)
        self.pick.activated.connect(self.show_page)
        for widget in (self.previous, self.pick, self.following):
            top.addWidget(widget)
        top.addSpacing(16)
        top.addWidget(button("Open player", self.leave.emit, "play", "Return to the player   Esc"))
        root.addLayout(top)
        content = QHBoxLayout()
        content.setSpacing(18)
        root.addLayout(content, 1)
        left = QVBoxLayout()
        content.addLayout(left, 7)
        self.image = StudyPage()
        self.image.pin_selected.connect(self.select_pin)
        self.image.pin_placed.connect(self.place_pin)
        self.image.clicked.connect(lambda: self.image.enlarge(self.pick.currentText()))
        self.image.setToolTip("Right-click to pin a note to the selected passage. Click to enlarge.")
        left.addWidget(self.image, 1)
        self.position = QLabel(objectName="sub")
        left.addWidget(self.position, alignment=Qt.AlignCenter)
        rail = QFrame(objectName="rail")
        rail.setMinimumWidth(320)
        content.addWidget(rail, 3)
        column = QVBoxLayout(rail)
        column.setContentsMargins(14, 15, 10, 10)
        head = QHBoxLayout()
        self.caption = label("Explanations", "brand")
        head.addWidget(self.caption, 1)
        self.count = QLabel(objectName="stamp")
        head.addWidget(self.count)
        column.addLayout(head)
        self.hint = label("", "sub")
        column.addWidget(self.hint)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        column.addWidget(self.scroll, 1)

    def bind(self, panel, seconds):
        self.panel = panel
        track = self.track = panel.track
        self.path = track.folder / "study_notes.json"
        self.digest = None
        self.personal = {}
        self.pins = {}
        if self.path.exists():
            self.digest = sha256(self.path)
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if (data["video"] != track.slides.video_id or data["words"] != track.words_id
                    or not isinstance(data["notes"], dict)):
                raise ValueError("The study notes belong to another transcript.")
            self.personal = data["notes"]
            self.pins = data.get("pins", {})
            if not isinstance(self.pins, dict) or not all(isinstance(v, str) for v in self.personal.values()):
                raise ValueError("Invalid study notes file.")
        try:
            notes = saved_notes(track)
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            notes = {}
        self.groups = excerpts(track, notes)
        self.pages = panel.slides.all_pages()
        if None in self.groups:
            self.pages.append(None)
        self.pick.clear()
        for page in self.pages:
            self.pick.addItem(panel.name(page) + ("" if page in self.groups else "  ·  No passages"))
        self.current = track.at_time(seconds)
        page = track.alignment.passages[self.current].page
        self.show_page(self.pages.index(page), self.current)

    def step(self, delta):
        index = self.pick.currentIndex()+delta
        if 0 <= index < len(self.pages):
            self.show_page(index)

    def show_page(self, index, focus=None):
        self.pick.setCurrentIndex(index)
        page = self.pages[index]
        self.previous.setEnabled(index > 0)
        self.following.setEnabled(index+1 < len(self.pages))
        self.deck.setText(next((d.path.replace("\\", "/").split("/")[-1] for d in self.panel.slides.decks
                                if page and d.id == page.deck), "General discussion"))
        nearby = []
        if page:
            for j in (index+1, index-1, index+2, index-2):
                if 0 <= j < len(self.pages):
                    other = self.pages[j]
                    if other and other.deck == page.deck:
                        nearby.append(other.number)
        if page:
            self.panel.preview(self.image, page, nearby)
        parts = self.groups.get(page, [])
        total = len(self.pages) - int(None in self.groups)
        hint = "    ·    Right-click to pin a note" if parts and page else ""
        self.position.setText(f"{index+1} of {total} pages    ·    Click to enlarge{hint}")
        self.count.setText(str(len(parts)))
        self.caption.setText("Slide notes" if any(p.summary for p in parts) else "Explanations")
        self.hint.setText("Saved notes and timed speech" if any(p.summary for p in parts)
                          else "Original transcript  ·  Click a time to select a passage")
        container = QWidget()
        column = QVBoxLayout(container)
        column.setContentsMargins(0, 4, 5, 6)
        column.setSpacing(10)
        self.cards = []
        self.editors = []
        self.image.pins = {}
        self.image.bounds = ()
        self.current = self.selected = None
        if not parts:
            self.hint.setText("No transcript passages are assigned to this slide.")
        chosen = 0
        for i, part in enumerate(parts):
            if focus is not None and part.first <= focus < part.end:
                chosen = i
            card = self.make_card(part, i)
            column.addWidget(card)
            self.cards.append(card)
        column.addStretch()
        self.scroll.setWidget(container)
        if parts:
            self.highlight(chosen)
        self.scroll.verticalScrollBar().setValue(0)
        if chosen:
            self.scroll.ensureWidgetVisible(self.cards[chosen])

    def make_card(self, part, index):
        card = QFrame(objectName="entry")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(13, 11, 13, 11)
        layout.setSpacing(9)
        passages = self.track.alignment.passages[part.first:part.end]
        start = self.track.times(passages[0])[0]
        end = max(self.track.times(p)[1] for p in passages)
        header = QHBoxLayout()
        header.addWidget(button(f"{index+1}   {stamp(start)} – {stamp(end)}", lambda: self.highlight(index),
                                tip="Select this passage for a slide pin", style="flat"))
        header.addStretch()
        if any(p.review for p in passages):
            header.addWidget(label("Check page", "personal"))
        layout.addLayout(header)
        if part.title:
            layout.addWidget(label(part.title, "title"))
        speech = label(" ".join(self.track.text(p) for p in passages), "speech")
        if part.summary:
            layout.addWidget(label(part.summary, "speech"))
            speech.hide()
            reveal = button("Original words", lambda: speech.setVisible(speech.isHidden()), style="flat")
            layout.addWidget(reveal, alignment=Qt.AlignLeft)
        layout.addWidget(speech)
        key = str(passages[0].start)
        page = passages[0].page
        page_id = f"{page.deck}:{page.number}" if page else ""
        pin = self.pins.get(key)
        if (isinstance(pin, list) and len(pin) == 3 and pin[0] == page_id
                and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in pin[1:])):
            self.image.pins[index] = pin[1:]
        personal = label(self.personal.get(key, ""), "personal")
        personal.setVisible(bool(personal.text()))
        layout.addWidget(personal)
        actions = QHBoxLayout()
        def watch():
            self.highlight(index)
            self.replay.emit(start, end)
        actions.addWidget(button("Rewatch", watch, "play", f"Rewatch from {stamp(start)}", "watch", MINT))
        actions.addStretch()
        if part.bounds:
            actions.addWidget(button("Locate", lambda: self.highlight(index), tip="Highlight on slide"))
        def edit(point=None):
            self.highlight(index)
            text, ok = QInputDialog.getMultiLineText(self, "My note", f"{self.pick.currentText()}  ·  {stamp(start)}",
                                                    self.personal.get(key, ""))
            if not ok:
                return
            updated = dict(self.personal)
            pins = dict(self.pins)
            if text.strip():
                updated[key] = text.strip()
                if point:
                    pins[key] = [page_id, *point]
            else:
                updated.pop(key, None)
                pins.pop(key, None)
            try:
                if (sha256(self.path) if self.path.exists() else None) != self.digest:
                    raise ValueError("Notes changed outside the player. Reopen Study slides.")
                save_json(self.path, dict(video=self.track.slides.video_id, words=self.track.words_id,
                                          notes=updated, pins=pins))
                self.digest = sha256(self.path)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Could not save note", str(exc))
                return
            self.personal = updated
            self.pins = pins
            if not text.strip():
                self.image.pins.pop(index, None)
            elif point:
                self.image.pins[index] = point
            self.image.update()
            personal.setText(text.strip())
            personal.setVisible(bool(text.strip()))
            add.setText("Edit note" if text.strip() else "Add note")
        self.editors.append(edit)
        add = button("Edit note" if personal.text() else "Add note", lambda: edit(), style="flat")
        actions.addWidget(add)
        layout.addLayout(actions)
        return card

    def select_pin(self, index):
        self.highlight(index)
        self.scroll.ensureWidgetVisible(self.cards[index])

    def place_pin(self, x, y):
        if self.selected is not None and self.pages[self.pick.currentIndex()]:
            self.editors[self.selected]((x, y))

    def highlight(self, index):
        self.selected = index
        for i, card in enumerate(self.cards):
            card.setProperty("active", i == index)
            card.style().unpolish(card)
            card.style().polish(card)
        part = self.groups[self.pages[self.pick.currentIndex()]][index]
        self.current = part.first
        if self.pages[self.pick.currentIndex()] is None:
            passage = self.track.alignment.passages[self.current]
            page = self.panel.slides.context_page(self.track.starts[passage.start])
            self.panel.preview(self.image, page)
            self.position.setText("Last visible slide   ·   " + self.panel.name(page) if page else "General discussion")
        self.image.bounds = part.bounds
        self.image.update()

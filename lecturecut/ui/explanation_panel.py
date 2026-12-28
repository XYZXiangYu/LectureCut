"""Review the spoken topic independently from the page visible in the video."""

from collections import Counter
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QFrame, QLabel, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy,
    QSpinBox, QVBoxLayout, QWidget,
)

from lecturecut.slides.explanation_match import match
from lecturecut.slides.explanations import ExplanationTrack, visible_pages
from lecturecut.ui.player_widgets import AMBER, MINT, SOFT, STYLE, VIOLET, button, stamp, time_range
from lecturecut.ui.slide_panel import MatchJob, PageView
from lecturecut.ui.slide_setup import note, row
from lecturecut.slides.slides import Page


def plain_text(height):
    text = QPlainTextEdit()
    text.setReadOnly(True)
    text.setFixedHeight(height)
    text.setStyleSheet("QPlainTextEdit {background:#12171f; border:0; border-radius:6px; padding:4px;}")
    return text


def flexible(widget):
    widget.setMinimumWidth(0)
    widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
    return widget


class AssignDialog(QDialog):
    """Select one primary page, plus any related pages across the linked PDFs."""

    def __init__(self, owner, passage):
        super().__init__(owner)
        self.setWindowTitle("Assign explanation · Lecture Cut")
        self.setStyleSheet(STYLE + "QDialog {background:#101318;}")
        self.resize(550, 525)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.addWidget(QLabel("Where does this explanation belong?", objectName="brand"))
        text = plain_text(90)
        text.setPlainText(owner.track.text(passage))
        layout.addWidget(text)
        self.primary = flexible(QComboBox())
        self.primary.setAccessibleName("Primary page")
        self.primary.addItem("General discussion / no slide", None)
        row(layout, QLabel("Primary page"), self.primary).setStretch(1, 1)
        layout.addWidget(note("Select any other pages discussed here. Each word belongs to one primary page."))
        self.links = QListWidget()
        self.links.setStyleSheet("""
            QListWidget::item {padding:4px;}
            QListWidget::indicator {width:14px;height:14px;border:1px solid #536478;border-radius:4px;}
            QListWidget::indicator:checked {background:#5ee4c5;border:1px solid #5ee4c5;}
        """)
        self.links.setAccessibleName("Related slides")
        layout.addWidget(self.links)
        self.pages = []
        first_link = None
        visible = owner.visible(passage)
        for deck in owner.slides.decks:
            for n in range(deck.first, deck.last+1):
                page = Page(deck.id, n)
                label = f"{owner.name(page)}   ·   {Path(deck.path).name}"
                if page in visible:
                    label += "   ·   On screen"
                self.pages.append(page)
                self.primary.addItem(label, page)
                item = QListWidgetItem(label)
                item.setCheckState(Qt.Checked if page in passage.related else Qt.Unchecked)
                if page in visible:
                    item.setForeground(QColor(MINT))
                self.links.addItem(item)
                if page == passage.page:
                    self.primary.setCurrentIndex(len(self.pages))
                if page in passage.related and first_link is None:
                    first_link = item
        self.primary.currentIndexChanged.connect(self.mark_primary)
        self.mark_primary()
        if first_link is not None:
            QTimer.singleShot(0, self, lambda: self.links.scrollToItem(first_link, QAbstractItemView.PositionAtCenter))
        row(layout, None, button("Cancel", self.reject), button("Save assignment", self.accept, style="primary"))

    def mark_primary(self):
        for i in range(len(self.pages)):
            self.links.item(i).setHidden(i+1 == self.primary.currentIndex())
        if self.primary.currentIndex():
            near = min(len(self.pages)-1, self.primary.currentIndex())
            near = max(0, near-1) if near == self.primary.currentIndex()-1 else near
            self.links.scrollToItem(self.links.item(near), QAbstractItemView.PositionAtCenter)

    def values(self):
        page = self.primary.currentData()
        links = tuple(p for i, p in enumerate(self.pages)
                      if p != page and self.links.item(i).checkState() == Qt.Checked)
        return page, links


class BoundaryDialog(QDialog):
    def __init__(self, owner, left, right=None):
        super().__init__(owner)
        self.setStyleSheet(STYLE + "QDialog {background:#101318;}")
        self.setWindowTitle("Word boundary · Lecture Cut")
        self.resize(520, 425)
        self.track = owner.track
        self.start, self.end = left.start, (right or left).end
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        title = "Move the boundary" if right else "Split this passage"
        layout.addWidget(QLabel(title, objectName="brand"))
        layout.addWidget(note("Choose the first word of the second passage. Both passages will be locked."))
        layout.addWidget(QLabel(owner.name(left.page), objectName="saved"))
        self.before, self.after = plain_text(100), plain_text(100)
        layout.addWidget(self.before)
        self.position = QSpinBox()
        self.position.setRange(2, self.end-self.start)
        self.position.setValue(left.end-left.start+1 if right else (self.end-self.start)//2+1)
        self.position.setAccessibleName("First word of second passage")
        self.marker = flexible(QLabel("", objectName="stamp"))
        self.marker.setTextFormat(Qt.PlainText)
        prev = button("", self.position.stepDown, "left", "Move one word earlier", "flat")
        after = button("", self.position.stepUp, "right", "Move one word later", "flat")
        row(layout, QLabel("Before word"), prev, self.position, after, self.marker).setStretch(4, 1)
        layout.addWidget(QLabel(owner.name((right or left).page), objectName="saved"))
        layout.addWidget(self.after)
        row(layout, None, button("Cancel", self.reject),
            button("Move boundary" if right else "Split", self.accept, style="primary"))
        self.position.valueChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        self.word = self.start + self.position.value() - 1
        words = self.track.words
        self.before.setPlainText(" ".join(w["text"] for w in words[self.start:self.word]))
        self.before.verticalScrollBar().setValue(self.before.verticalScrollBar().maximum())
        self.after.setPlainText(" ".join(w["text"] for w in words[self.word:self.end]))
        self.marker.setText(f'{stamp(words[self.word]["start"], True)}   {words[self.word]["text"]}')


class ExplanationPanel(QWidget):
    seek = Signal(float)
    play = Signal(float, float)
    pause = Signal()
    busy = Signal(bool)
    show_slides = Signal()
    request_transcription = Signal()
    matched = Signal()

    def __init__(self):
        super().__init__()
        self.track = self.job = None
        self.current = self.displayed = None
        self.t = 0.
        self.verified = set()
        self.rows = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.status = flexible(QLabel("", objectName="sub"))
        self.match = button("Match transcript", self.run, "captions", "Match words to slides locally",
                            "primary", "#10322d")
        self.notes = QPushButton("Slide notes")
        self.notes.setEnabled(False)
        self.notes.setToolTip("Slide notes are still being tested and are unavailable in this release.")
        self.notes.setAccessibleDescription(self.notes.toolTip())
        row(layout, self.status, self.notes, self.match).setStretch(0, 1)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(18)
        self.progress.setAlignment(Qt.AlignCenter)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.empty = QWidget()
        setup = QVBoxLayout(self.empty)
        setup.addStretch()
        setup.addWidget(QLabel("Match explanations to slides", objectName="brand"))
        self.intro = note("")
        setup.addWidget(self.intro)
        self.link = button("Link timed transcript", self.link_transcript, "open")
        self.transcribe = button("Transcribe this video", self.request_transcription.emit, "captions", style="primary")
        self.setup = button("Open Slides", lambda: self.show_slides.emit(), "slides")
        setup.addWidget(self.transcribe)
        setup.addWidget(self.link)
        setup.addWidget(self.setup)
        setup.addStretch()
        layout.addWidget(self.empty, 1)

        self.body = QWidget()
        layout.addWidget(self.body, 1)
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        self.filter = flexible(QComboBox())
        self.filter.setFocusPolicy(Qt.NoFocus)
        self.filter.setAccessibleName("Filter by slide or review status")
        self.filter.activated.connect(self.filter_changed)
        self.read = button("Page text", self.read_page, tip="Read or copy the full transcript assigned to this page")
        self.review = button("Next review", self.next_review, tip="Next uncertain explanation   Alt+Down")
        row(body, self.filter, self.read, self.review).setStretch(0, 1)
        self.title = flexible(QLabel("", objectName="title"))
        self.screen = flexible(QLabel("", objectName="sub"))
        self.image = PageView()
        self.image.setToolTip("Enlarge the page being explained")
        self.image.clicked.connect(self.enlarge)
        body.addWidget(self.image, 3)
        body.addWidget(self.title)
        body.addWidget(self.screen)
        self.assign = button("Assign…", self.assign_page, tip="Move to any PDF page and add related pages")
        self.split = button("Split…", lambda: self.cut(), tip="Split this passage at a word")
        self.confirm = button("Confirm", self.toggle_lock, "check", "Confirm or unlock this passage   Alt+Enter")
        self.more = button("•••", self.menu, tip="Change a boundary or inspect a related slide")
        row(body, self.assign, self.split, self.confirm, self.more).setStretch(0, 1)
        self.list = QListWidget()
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setMinimumHeight(64)
        self.list.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.list.setAccessibleName("Timed explanations")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setUniformItemSizes(True)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setStyleSheet("""
            QListWidget::item {padding:6px; border-radius:5px;}
            QListWidget::item:selected {background:#244441; color:#b9faea;}
            QListWidget::item:hover {background:#313c4b;}
        """)
        self.list.itemClicked.connect(lambda item: self.go(self.rows[self.list.row(item)]))
        body.addWidget(self.list, 3)

        self.footer = QFrame(objectName="panel")
        foot = QVBoxLayout(self.footer)
        foot.setContentsMargins(12, 6, 12, 8)
        foot.setSpacing(4)
        self.when = flexible(QLabel("", objectName="stamp"))
        self.listen = button("Play passage", self.play_passage, "play", "Play the complete original recording excerpt")
        self.back = button("", lambda: self.history(), "undo", "Undo explanation change", "flat")
        self.forward = button("", lambda: self.history(True), "redo", "Redo explanation change", "flat")
        row(foot, self.when, self.listen, self.back, self.forward).setStretch(0, 1)
        self.text = plain_text(75)
        self.text.setAccessibleName("Complete passage")
        foot.addWidget(self.text)
        self.why = flexible(QLabel("", objectName="sub"))
        foot.addWidget(self.why)

    @property
    def state(self):
        return self.track.alignment

    @property
    def slides(self):
        return self.slide_track.alignment

    @property
    def ready(self):
        return bool(self.track and self.state.passages)

    def open(self, session, slides):
        self.slide_track = slides
        self.builtin = session.data["words"]
        self.can_transcribe = (session.data.get("stage") == "slides"
                               and session.data["source"].get("audio_stream") is not None)
        self.track = None
        self.error = ""
        self.verified.clear()
        self.t = 0.
        self.current = self.displayed = None
        self.filter.clear()
        self.list.clear()
        self.image.display()
        self.footer.hide()
        if slides:
            try:
                self.track = ExplanationTrack(slides, self.builtin)
            except Exception as exc:
                self.error = f"Could not load explanations. {exc}"

    def link_transcript(self):
        self.pause.emit()
        path, _ = QFileDialog.getOpenFileName(self, "Link timeline, project or timed transcript",
                                              str(self.slide_track.folder), "Transcript files (*.json)")
        if path:
            try:
                self.track = ExplanationTrack(self.slide_track, [], link=Path(path))
                self.error = ""
                self.refresh(self.t)
            except Exception as exc:
                QMessageBox.warning(self, "Could not link transcript", str(exc))

    def name(self, page):
        if not page:
            return "General discussion"
        number = self.numbers.get(page.deck)
        if not number:
            return f"Missing PDF · Page {page.number}"
        prefix = f"PDF {number} · " if len(self.numbers) > 1 else ""
        return f"{prefix}Page {page.number}"

    def visible(self, passage):
        return visible_pages(self.track.words, self.slides.visits, passage.start, passage.end)

    def refresh(self, t, word=None):
        self.t = t
        self.numbers = {d.id: i for i, d in enumerate(self.slides.decks, 1)} if self.slide_track else {}
        self.current = self.displayed = None
        self.verified.clear()
        ready = self.ready
        self.body.setVisible(ready)
        self.empty.setVisible(not ready)
        self.footer.setVisible(ready and not self.isHidden() and not self.window().isFullScreen())
        words = bool(self.track and self.track.words)
        visits = bool(self.slide_track and any(v.page for v in self.slides.visits))
        self.link.setVisible(bool(self.slide_track and not self.builtin and not words))
        self.transcribe.setVisible(bool(self.can_transcribe and self.track and not words and not self.error))
        self.setup.setVisible(not visits)
        self.notes.setVisible(ready)
        self.back.setEnabled(bool(self.track and self.track.undo and not self.job))
        self.forward.setEnabled(bool(self.track and self.track.redo and not self.job))
        self.match.setEnabled(bool(visits and words and not (self.job and self.job.cancelled)))
        self.match.setText("Cancel" if self.job else "Rematch" if ready else "Match transcript")
        self.status.setText("Offline · Word timestamps")
        self.status.setStyleSheet("")
        self.status.setToolTip("")
        if not ready:
            info = []
            if self.error:
                info.append(self.error)
            elif not words:
                if self.can_transcribe:
                    info.append("Transcribe this video with Gemini or import saved words. "
                                "Matching to your slides runs locally.")
                info.append("Link a LectureCut project, timeline or raw JSON with timestamps for each word. "
                            "For raw transcripts, check that the recording and start time match.")
            if not visits:
                info.append("Add PDFs in Slides and match the video or mark slide visits by hand.")
            if visits and words:
                info.append(f"Match all {len(self.track.words):,} words to the pages being discussed. "
                            "Includes speech removed from the edit. The original transcript and slides stay unchanged.")
            self.intro.setText("\n\n".join(info))
            return
        passages = self.state.passages
        self.flagged = [i for i, p in enumerate(passages) if p.review]
        if self.track.stale:
            self.status.setText("Source changed · Rematch needed")
            self.status.setStyleSheet(f"color:{AMBER}")
        else:
            self.status.setText(f"{len(passages):,} passages  ·  {len(self.flagged)} to review")
            self.status.setStyleSheet("")
        self.status.setToolTip(f"{len(self.track.words):,} original words. Changes save automatically.")
        self.review.setEnabled(bool(self.flagged))
        mode = self.filter.currentData()
        self.filter.clear()
        self.filter.addItem("All passages", "all")
        self.filter.addItem("Needs review", "review")
        self.filter.addItem("Confirmed", "manual")
        self.filter.addItem("General discussion", "general")
        pages = Counter(page for p in passages for page in (p.page, *p.related) if page)
        for page in dict.fromkeys([*self.slides.all_pages(), *pages]):
            self.filter.addItem(f"{self.name(page)}  ·  {pages[page]}", page)
        self.filter.setCurrentIndex(next((i for i in range(self.filter.count())
                                          if self.filter.itemData(i) == mode), 0))
        index = self.state.index(word) if word is not None else self.track.at_time(t)
        self.populate()
        if word is not None and index not in self.rows:
            self.filter.setCurrentIndex(0)
            self.populate()
        self.select(index if index in self.rows else self.rows[0] if self.rows else None)

    def populate(self):
        mode = self.filter.currentData()
        self.rows = []
        self.list.clear()
        for i, p in enumerate(self.state.passages):
            if not (mode == "all" or (mode == "review" and p.review) or
                    (mode == "manual" and p.manual) or (mode == "general" and not p.page)
                    or mode == p.page or mode in p.related):
                continue
            self.rows.append(i)
            tag = "Related" if mode in p.related else "Review" if p.review else "Locked" if p.manual else ""
            title = f"{stamp(self.track.starts[p.start], True)}     {self.name(p.page)}"
            if tag:
                title += "   ·   " + tag
            text = self.track.text(p)
            item = QListWidgetItem(title + "\n" + text)
            item.setForeground(QColor(VIOLET if p.manual else AMBER if p.review else SOFT))
            item.setToolTip(text)
            self.list.addItem(item)
        self.list.setEnabled(bool(self.rows))

    def filter_changed(self):
        self.pause.emit()
        self.populate()
        if self.rows:
            self.go(self.rows[0])
        else:
            self.select(None)

    def select(self, index):
        self.current = index
        p = self.state.passages[index] if index is not None else None
        for widget in (self.listen, self.assign, self.split, self.confirm, self.more):
            widget.setEnabled(p is not None and not self.job)
        self.read.setEnabled(p is not None)
        if p is None:
            mode = self.filter.currentData()
            self.displayed = mode if isinstance(mode, Page) else None
            if self.displayed:
                self.preview(self.image, self.displayed)
                self.title.setText(f"{self.name(mode)}  ·  No transcript passages")
            else:
                self.image.display(message="No passages match this filter.")
                self.title.setText("Choose another filter to see passages.")
            for widget in (self.when, self.screen, self.text, self.why):
                widget.clear()
            return
        self.split.setEnabled(p.end-p.start > 1 and not self.job)
        self.confirm.setText("Unlock" if p.manual else "Confirm")
        self.list.setCurrentRow(self.rows.index(index))
        if not self.list.underMouse():
            self.list.scrollToItem(self.list.currentItem(), QAbstractItemView.PositionAtCenter)
        self.when.setText(time_range(*self.track.times(p)))
        self.text.setPlainText(self.track.text(p))
        self.text.verticalScrollBar().setValue(0)
        visible = " → ".join(self.name(x) if x else "No slide" for x in self.visible(p))
        self.screen.setText("On screen   " + visible)
        self.screen.setToolTip(visible)
        links = "   ·   Also " + ", ".join(self.name(x) for x in p.related) if p.related else ""
        self.title.setText(f"Explaining   {self.name(p.page)}{links}")
        self.title.setToolTip(self.title.text())
        category = "Locked" if p.manual else "Review" if p.review else "Automatic"
        self.why.setText(f"{category}   ·   {p.reason}")
        self.why.setStyleSheet("color:" + (VIOLET if p.manual else AMBER if p.review else MINT))
        self.why.setToolTip(self.why.text())
        if p.page is None:
            self.show_context(self.track.starts[p.start])
        elif self.displayed != p.page:
            self.displayed = p.page
            self.preview(self.image, p.page)

    def show_context(self, seconds):
        page = self.slides.context_page(seconds)
        if page:
            self.screen.setText("Last visible slide   " + self.name(page))
        if self.displayed != page or page is None:
            self.displayed = page
            self.preview(self.image, page)

    def preview(self, view, page, nearby=()):
        if not page:
            view.display(message="General discussion · No assigned slide")
            return
        try:
            if page.deck not in self.numbers:
                raise ValueError("Restore the linked PDF in Slides or choose another page.")
            deck = self.slides.decks[self.numbers[page.deck]-1]
            if deck not in self.verified:
                deck.verify(self.track.folder)
                self.verified.add(deck)
            view.render(self.track.folder / deck.path, page.number, nearby)
        except Exception as exc:
            view.display(message=str(exc))

    def enlarge(self):
        self.pause.emit()
        self.image.enlarge(self.name(self.displayed))

    def inspect(self, page):
        view = PageView()
        view.setParent(self)
        self.preview(view, page)
        if view.page.isNull():
            QMessageBox.warning(self, "Page unavailable", view.message)
        else:
            view.enlarge(self.name(page))
        view.deleteLater()

    def sync(self, t):
        self.t = t
        if not self.ready:
            return
        i = self.track.at_time(t)
        if i != self.current and i in self.rows:
            self.select(i)
        if i == self.current and self.state.passages[i].page is None:
            self.show_context(t)

    def go(self, i):
        if i not in self.rows:
            self.filter.setCurrentIndex(0)
            self.populate()
        self.select(i)
        self.seek.emit(self.track.starts[self.state.passages[i].start])

    def next_review(self):
        if not self.ready or not self.flagged:
            return
        current = self.current if self.current is not None else -1
        self.go(next((i for i in self.flagged if i > current), self.flagged[0]))

    def play_passage(self):
        if self.current is not None:
            self.play.emit(*self.track.times(self.state.passages[self.current]))

    def read_page(self):
        self.pause.emit()
        mode = self.filter.currentData()
        page = mode if isinstance(mode, Page) else self.state.passages[self.current].page
        dialog = QDialog(self)
        dialog.setStyleSheet(STYLE + "QDialog {background:#101318;}")
        dialog.setWindowTitle("Page transcript · Lecture Cut")
        dialog.resize(640, 550)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.addWidget(QLabel(self.name(page), objectName="brand"))
        count = sum(p.end-p.start for p in self.state.passages if p.page == page)
        links = sum(page in p.related for p in self.state.passages)
        layout.addWidget(note(f"{count:,} original words across all visits. "
                              f"Related passages listed separately in the page filter · {links}"))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setStyleSheet("background:#12171f; border:0; border-radius:6px; padding:10px; font-size:15px;")
        text.setPlainText(self.track.page_text(page))
        layout.addWidget(text)
        copy = button("Copy text", lambda: QApplication.clipboard().setText(text.toPlainText()),
                      "copy", style="primary", color="#10322d")
        copy.setEnabled(bool(count))
        copy.clicked.connect(lambda: copy.setText("Copied"))
        row(layout, None, button("Close", dialog.accept), copy)
        dialog.exec()
        dialog.deleteLater()

    def edit(self, operation, word):
        if self.job or not self.track:
            return False
        self.pause.emit()
        try:
            operation()
        except Exception as exc:
            QMessageBox.warning(self, "Could not save explanations", str(exc))
            return False
        self.refresh(self.t, word)
        return True

    def history(self, redo=False):
        if not self.track or self.job:
            return
        word = self.state.passages[self.current].start if self.current is not None else None
        self.edit(lambda: self.track.history(redo), word)

    def update_assignment(self, i, page, related=()):
        p = self.state.passages[i]
        self.edit(lambda: self.track.change(self.state.assign(i, page, related)), p.start)

    def assign_page(self):
        self.pause.emit()
        i = self.current
        dialog = AssignDialog(self, self.state.passages[i])
        if dialog.exec():
            self.update_assignment(i, *dialog.values())
        dialog.deleteLater()

    def toggle_lock(self):
        if self.job or self.current is None:
            return
        i = self.current
        p = self.state.passages[i]
        if p.manual:
            self.edit(lambda: self.track.change(self.state.unlock(i)), p.start)
        else:
            self.update_assignment(i, p.page, p.related)

    def cut(self, *, boundary=False):
        self.pause.emit()
        i = self.current
        left = self.state.passages[i]
        right = self.state.passages[i+1] if boundary else None
        dialog = BoundaryDialog(self, left, right)
        if dialog.exec():
            fn = self.state.boundary if boundary else self.state.split
            if self.edit(lambda: self.track.change(fn(i, dialog.word)), dialog.word):
                self.go(self.state.index(dialog.word))
        dialog.deleteLater()

    def menu(self):
        self.pause.emit()
        i = self.current
        p = self.state.passages[i]
        menu = QMenu(self)
        if i+1 < len(self.state.passages):
            menu.addAction("Move boundary with next passage…", lambda: self.cut(boundary=True))
        if p.page:
            menu.addAction("Mark as general discussion", lambda: self.update_assignment(i, None))
        alternatives = dict.fromkeys((*self.visible(p), *p.related))
        for page in alternatives:
            if page and page != p.page:
                menu.addSeparator()
                menu.addAction("View " + self.name(page), lambda checked=False, q=page: self.inspect(q))
                menu.addAction("Move to " + self.name(page),
                               lambda checked=False, q=page: self.update_assignment(i, q))
                if page not in p.related and p.page:
                    menu.addAction("Also link " + self.name(page),
                                   lambda checked=False, q=page: self.update_assignment(i, p.page, (*p.related, q)))
        menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        menu.deleteLater()

    def run(self):
        if self.job:
            self.cancel()
            return
        self.pause.emit()
        self.job = MatchJob(match, self.track)
        self.busy.emit(True)
        self.job.progress.connect(self.progress_changed)
        self.job.finished.connect(self.finished)
        self.progress_changed(0, "Reading slides")
        self.progress.show()
        self.match.setText("Cancel")
        for widget in (self.assign, self.confirm, self.split, self.more, self.back, self.forward, self.notes):
            widget.setEnabled(False)
        self.job.start()

    def progress_changed(self, value, message):
        self.progress.setValue(value)
        self.progress.setFormat(f"{message}   {value}%")

    def cancel(self):
        self.match.setEnabled(False)
        self.job.cancelled = True
        self.job.requestInterruption()

    def finished(self):
        job, self.job = self.job, None
        first_match = not self.ready
        self.progress.hide()
        if job.result is not None and not job.cancelled:
            try:
                self.track.accept(job.result)
            except Exception as exc:
                job.error = str(exc)
        self.refresh(self.t)
        self.busy.emit(False)
        if job.error and not job.cancelled:
            QMessageBox.warning(self, "Could not match transcript", job.error)
        elif first_match and job.result is not None and not job.cancelled:
            self.matched.emit()
        job.deleteLater()

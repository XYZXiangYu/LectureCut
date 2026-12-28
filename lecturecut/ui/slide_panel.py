"""Synchronized PDF viewer and original-clock slide review in the player."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QThread, QThreadPool, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFrame, QLabel, QListWidget, QListWidgetItem,
    QMenu, QMessageBox, QProgressBar, QSizePolicy, QSpinBox, QToolTip, QVBoxLayout, QWidget,
)

from lecturecut.ui.player_widgets import AMBER, MINT, SOFT, VIOLET, button, stamp, time_range
from lecturecut.ui.slide_setup import AreaDialog, DeckDialog, note, row
from lecturecut.slides.slides import Page, SlideTrack, at, render_page


def scan_video(video, stream, track, progress):
    from lecturecut.slides.slide_match import scan
    return scan(video, stream, track, progress)


class MatchJob(QThread):
    progress = Signal(int, str)

    def __init__(self, task, *args):
        super().__init__()
        self.task, self.args = task, args
        self.cancelled = False
        self.result = self.error = self.last = None

    def report(self, percent, text):
        if self.cancelled or self.isInterruptionRequested():
            raise InterruptedError()
        if self.last != (percent, text):
            self.last = percent, text
            self.progress.emit(percent, text)

    def run(self):
        try:
            self.result = self.task(*self.args, progress=self.report)
        except InterruptedError:
            pass
        except ImportError:
            self.error = "Run setup_player.ps1 to install OpenCV and PDF support."
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__


def page_image(path, number, size):
    data = render_page(path, number, size)
    h, w, channels = data.shape
    fmt = QImage.Format_BGR888 if channels == 3 else QImage.Format_RGB32
    return QImage(data.data, w, h, data.strides[0], fmt).copy()


class PageCache(QObject):
    """One PDF worker per player. Superseded navigation never queues a backlog."""
    rendered = Signal(object, object)
    preview, full = 512, 1600

    def __init__(self, parent):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.cache = OrderedDict()
        self.pending = {}
        self.active = None
        self.rendered.connect(self.complete, Qt.QueuedConnection)

    def request(self, view, path, number, nearby):
        stat = path.stat()
        source = (path, stat.st_mtime_ns, stat.st_size)
        view.display(message="Loading slide…")
        key = (source, number)
        view.requested = key
        for size in (self.full, self.preview):
            cached = (key, size)
            if cached in self.cache:
                self.cache.move_to_end(cached)
                view.present(self.cache[cached])
                break
        # Show a fast first image on a miss. Prepare near pages before refining them.
        neighbors = [(source, n) for n in nearby]
        self.pending[view] = [(key, self.preview)] if view.page.isNull() else []
        self.pending[view] += [(k, self.preview) for k in neighbors]
        self.pending[view] += [(k, self.full) for k in [key, *neighbors]]
        self.pump()

    def pump(self):
        if self.active is not None:
            return
        choices = []
        for view, jobs in self.pending.items():
            while jobs and jobs[0] in self.cache:
                jobs.pop(0)
            if jobs:
                key, size = jobs[0]
                priority = (not view.isVisible(), not view.page.isNull(), size, key != view.requested)
                choices.append((priority, jobs[0]))
        if not choices:
            return
        _, job = min(choices, key=lambda item: item[0])
        self.active = job
        ((path, _, _), number), size = job

        def render():
            try:
                result = page_image(path, number, size)
            except Exception as exc:
                result = str(exc) or type(exc).__name__
            self.rendered.emit(job, result)

        self.pool.start(render)

    def complete(self, job, result):
        self.active = None
        key, size = job
        if not self.pending:
            return
        if isinstance(result, QImage):
            self.cache[job] = result
            # Keep recent full-resolution pages and a larger set of small previews.
            limit = 12 if size == self.full else 48
            same = [item for item in self.cache if item[1] == size]
            if len(same) > limit:
                del self.cache[same[0]]
        for view, jobs in list(self.pending.items()):
            if job in jobs:
                jobs.remove(job)
            if view.requested != key:
                continue
            if isinstance(result, QImage):
                if size == self.full or view.page.isNull():
                    view.present(result)
            elif size == self.full and view.page.isNull():
                view.display(message=result)
        self.pump()

    def reset(self):
        self.pending.clear()
        self.cache.clear()


class PageView(QWidget):
    clicked = Signal()
    available = Signal(bool)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(140, 96)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.setCursor(Qt.PointingHandCursor)
        self.page = QPixmap()
        self.message = ""
        self.cache = self.requested = None

    def display(self, pixmap=None, message=""):
        if self.cache:
            self.cache.pending.pop(self, None)
        self.requested = None
        self.page = pixmap or QPixmap()
        self.message = message
        self.available.emit(not self.page.isNull())
        self.update()

    def present(self, image):
        self.page = QPixmap.fromImage(image)
        self.message = ""
        self.available.emit(True)
        self.update()

    def render(self, path, number, nearby=()):
        if self.cache:
            self.cache.request(self, path, number, nearby)
        else:
            self.present(page_image(path, number, PageCache.full))

    def enlarge(self, title):
        if self.page.isNull():
            return
        dialog = QDialog(self)
        dialog.setStyleSheet("QDialog {background:#101318;}")
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        view = PageView()
        view.display(self.page)
        requested = self.requested

        def refine(ready):
            if ready and requested is not None and self.requested == requested:
                view.display(self.page)

        self.available.connect(refine)
        view.clicked.connect(dialog.accept)
        layout.addWidget(view)
        dialog.resize(self.window().size())
        dialog.exec()
        self.available.disconnect(refine)
        dialog.deleteLater()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#101318"))
        if self.page.isNull():
            p.setPen(QColor(SOFT))
            p.drawText(self.rect().adjusted(12, 4, -12, -4), Qt.AlignCenter | Qt.TextWordWrap, self.message)
        else:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            target = self.page.rect()
            target.setSize(self.page.size().scaled(self.size(), Qt.KeepAspectRatio))
            target.moveCenter(self.rect().center())
            p.drawPixmap(target, self.page)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()


class VisitBar(QWidget):
    """The slide rail always shows the original clock, including removed intervals."""
    seek = Signal(float)

    def __init__(self):
        super().__init__()
        self.visits = ()
        self.t = 0.
        self.setMinimumWidth(140)
        self.setFixedHeight(34)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAccessibleName("Slide visits on the original timeline")

    def paintEvent(self, _):
        if not self.visits:
            return
        p = QPainter(self)
        scale = (self.width()-2)/self.visits[-1].end
        current = at(self.visits, self.t)
        for i, v in enumerate(self.visits):
            x = round(v.start * scale)
            w = max(1, round(v.end * scale)-x-1)
            active = i == current
            color = VIOLET if v.manual else AMBER if v.review else MINT
            p.fillRect(x+1, 5, w, 24, QColor(color if active else
                       "#443957" if v.manual else "#6c4732" if v.review else ("#254846", "#315456")[i % 2]))
            if w > 26 and v.page:
                p.setPen(QColor("#10211e" if active else "#e2e8ef"))
                p.drawText(x+1, 5, w, 24, Qt.AlignCenter, str(v.page.number))
        p.fillRect(round(self.t*scale), 1, 2, 32, QColor("#eef2f7"))

    def visit(self, event):
        pos = max(0., event.position().x()-1)/max(1, self.width()-2)
        return self.visits[at(self.visits, pos * self.visits[-1].end)]

    def mousePressEvent(self, event):
        if self.visits and event.button() == Qt.LeftButton:
            self.seek.emit(self.visit(event).start)

    def mouseMoveEvent(self, event):
        if self.visits:
            v = self.visit(event)
            title = f"{self.decks[v.page.deck]}  ·  Page {v.page.number}" if v.page else "No slide"
            QToolTip.showText(event.globalPosition().toPoint(), f"{title}\n{time_range(v.start, v.end)}", self)


class SlidePanel(QWidget):
    seek = Signal(float)
    pause = Signal()
    busy = Signal(bool)

    def __init__(self):
        super().__init__()
        self.track = self.job = None
        self.current = self.displayed = None
        self.t = 0.
        self.verified = set()
        self.setMinimumWidth(365)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(7)
        self.empty = QFrame()
        setup = QVBoxLayout(self.empty)
        setup.addStretch()
        setup.addWidget(QLabel("Match slides to this video", objectName="brand"))
        self.intro = note("")
        setup.addWidget(self.intro)
        self.add = button("Add PDFs", self.manage, "new", style="primary", color="#10322d")
        setup.addWidget(self.add)
        setup.addStretch()
        outer.addWidget(self.empty, 1)

        self.controls = QWidget()
        outer.addWidget(self.controls, 1)
        layout = QVBoxLayout(self.controls)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.pdfs = button("PDFs", self.manage, "open", "Add, relink or limit PDF pages")
        self.area = button("Area", self.region, "crop", "Select presentation area")
        self.match = button("Match video", self.run, "slides", "Scan the original video locally",
                            "primary", "#10322d")
        row(layout, self.pdfs, self.area, None, self.match)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(18)
        self.progress.setAlignment(Qt.AlignCenter)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.decks = QComboBox()
        self.decks.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.decks.setFocusPolicy(Qt.NoFocus)
        self.decks.setAccessibleName("PDF deck")
        self.decks.activated.connect(self.select_deck)
        self.follow = button("Follow video", self.resume, tip="Return to the page shown in the video")
        self.follow.setCheckable(True)
        row(layout, self.decks, self.follow).setStretch(0, 1)
        self.image = PageView()
        self.image.setToolTip("Click to enlarge the PDF page")
        self.image.clicked.connect(self.enlarge)
        layout.addWidget(self.image, 4)
        self.page = QSpinBox()
        self.page.setButtonSymbols(QSpinBox.NoButtons)
        self.page.setKeyboardTracking(False)
        self.page.setAlignment(Qt.AlignCenter)
        self.page.setFixedWidth(55)
        self.page.setAccessibleName("PDF page")
        self.page.lineEdit().textEdited.connect(lambda: self.pause.emit())
        self.page.valueChanged.connect(self.select_number)
        self.count = QLabel("", objectName="sub")
        self.prev = button("", lambda: self.step(-1), "left", "Preview previous PDF page", "flat")
        self.next = button("", lambda: self.step(1), "right", "Preview next PDF page", "flat")
        self.jump = button("Visits", self.page_visits, tip="Go to an occurrence of this page")
        row(layout, self.prev, self.page, self.count, self.next, None, self.jump)
        self.set_here = button("Set from here", self.assign, tip="Assign the previewed page until the next boundary")
        self.confirm = button("Confirm", lambda: self.assign(whole=True), "check",
                              "Assign the previewed page to this entire visit   Alt+Enter")
        self.more = button("•••", self.menu, tip="No slide, unlock or merge this interval")
        row(layout, self.set_here, self.confirm, self.more).setStretch(0, 1)
        self.summary = QLabel("", objectName="sub")
        self.summary.setMinimumWidth(0)
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.review = button("Next review", self.next_review, tip="Next uncertain visit   Alt+Down")
        row(layout, self.summary, self.review).setStretch(0, 1)
        self.list = QListWidget()
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setMinimumHeight(54)
        self.list.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.list.setAccessibleName("Original slide intervals")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setStyleSheet("""
            QListWidget::item {padding:6px; border-radius:5px;}
            QListWidget::item:selected {background:#244441; color:#b9faea;}
            QListWidget::item:hover {background:#313c4b;}
        """)
        self.list.itemClicked.connect(lambda item: self.go(self.list.row(item)))
        layout.addWidget(self.list, 2)

        # Installed under the video, beside the ordinary playback controls.
        self.footer = QFrame(objectName="panel")
        footer = QVBoxLayout(self.footer)
        footer.setContentsMargins(12, 6, 12, 8)
        footer.setSpacing(3)
        self.live = QLabel("", objectName="title")
        self.live.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.now = QLabel("", objectName="stamp")
        row(footer, self.live, self.now).setStretch(0, 1)
        self.bar = VisitBar()
        self.bar.seek.connect(self.go_time)
        footer.addWidget(self.bar)
        self.saves = QLabel("Slide changes saved locally", objectName="sub")
        self.back = button("", lambda: self.history(), "undo", "Undo slide change", "flat")
        self.forward = button("", lambda: self.history(True), "redo", "Redo slide change", "flat")
        row(footer, self.saves, None, self.back, self.forward)
        self.image.available.connect(self.page_ready)

    def page_ready(self, available):
        self.set_here.setEnabled(available and not self.job)
        self.confirm.setEnabled(available and not self.job)

    @property
    def state(self):
        return self.track.alignment

    def open(self, session):
        self.track = None
        self.t = 0.
        self.video = session.source
        self.stream = session.data["source"].get("video_stream", 0)
        self.verified.clear()
        self.current = self.displayed = None
        self.bar.visits = ()
        self.intro.setText("Add one or more slide decks. LectureCut finds the pages shown, even if the lecture "
                           "starts midway through a PDF or returns to an earlier deck. Everything runs locally.")
        if self.stream is not None:
            try:
                self.track = SlideTrack(session.path, session.data["source"])
            except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
                self.intro.setText(f"Could not load slide_alignment.json. {exc}")
        self.add.setEnabled(self.track is not None)
        self.rebuild()

    def rebuild(self):
        ready = bool(self.track and self.state.decks)
        self.controls.setVisible(ready)
        self.empty.setVisible(not ready)
        self.back.setEnabled(bool(self.track and self.track.undo and not self.job))
        self.forward.setEnabled(bool(self.track and self.track.redo and not self.job))
        self.bar.setVisible(ready)
        self.current = self.displayed = None
        self.list.clear()
        self.decks.clear()
        self.image.display()
        self.live.setText("Slide timeline")
        self.now.clear()
        self.saves.setText("Changes save automatically" if ready else "Add PDFs to get started")
        if not ready:
            return
        self.area.setText("Area ✓" if self.state.crop else "Area")
        self.decks.addItems([f"{i}   {Path(d.path).name}" for i, d in enumerate(self.state.decks, 1)])
        self.bar.decks = {d.id: Path(d.path).name for d in self.state.decks}
        self.numbers = {d.id: i for i, d in enumerate(self.state.decks, 1)}
        self.bar.visits = self.state.visits
        self.bar.update()
        for v in self.state.visits:
            title = self.name(v.page)
            detail = "Confirmed" if v.manual else v.review or f"Score {v.score:.2f}"
            item = QListWidgetItem(f"{stamp(v.start, True)}     {title}     ·     {detail}")
            item.setForeground(QColor(VIOLET if v.manual else AMBER if v.review else SOFT))
            deck = self.bar.decks[v.page.deck] if v.page else ""
            score = f"   ·   Score {v.score:.2f}" if v.review and v.score else ""
            item.setToolTip(f"{deck}\n{time_range(v.start, v.end)}   ·   {detail}{score}")
            self.list.addItem(item)
        shown = len({v.page for v in self.state.visits if v.page})
        flagged = sum(bool(v.review) for v in self.state.visits)
        count = len(self.state.visits)
        pages = "1 page" if shown == 1 else f"{shown} pages"
        intervals = "1 interval" if count == 1 else f"{count} intervals"
        self.summary.setText(f"{pages}  ·  {intervals}  ·  {flagged} to review")
        self.summary.setToolTip("A score measures visual similarity, not the probability of a correct assignment.")
        self.review.setEnabled(bool(flagged))
        self.follow.setChecked(True)
        self.sync(self.t, force=True)

    def name(self, page):
        if not page:
            return "No slide"
        prefix = f"PDF {self.numbers[page.deck]}  ·  " if len(self.numbers) > 1 else ""
        return f"{prefix}Page {page.number}"

    def sync(self, t, force=False):
        self.t = t
        if not self.track or not self.state.decks:
            return
        self.bar.t = t
        self.bar.update()
        self.now.setText(f"Original  {stamp(t, True)}")
        i = at(self.state.visits, t)
        if self.current == i and not force:
            return
        self.current = i
        v = self.state.visits[i]
        self.list.setCurrentRow(i)
        if not self.list.underMouse():
            self.list.scrollToItem(self.list.item(i), QAbstractItemView.PositionAtCenter)
        self.live.setText(f"{self.name(v.page)}   ·   {time_range(v.start, v.end)}")
        if self.follow.isChecked():
            self.saves.setText("Changes save automatically")
            if v.page:
                self.show_page(v.page)
            else:
                self.displayed = None
                deck = self.state.decks[self.decks.currentIndex()]
                self.decks.setToolTip(str((self.track.folder / deck.path).resolve()))
                message = ("No slide assigned here." if self.state.scanned or v.manual else
                           "Run Match video to find slides automatically.")
                self.image.display(message=message + "\nOr choose a PDF page below to assign one.")
                self.jump.setText("Visits")
                self.jump.setEnabled(False)
                self.set_here.setEnabled(False)
                self.confirm.setEnabled(False)
                with QSignalBlocker(self.page):
                    self.page.setSpecialValueText("—")
                    self.page.setRange(deck.first - 1, deck.last)
                    self.page.setValue(deck.first - 1)
                self.count.setText(f"/ {deck.count}")
                self.prev.setEnabled(False)
                self.next.setEnabled(True)

    def resume(self):
        self.follow.setChecked(True)
        self.sync(self.t, force=True)

    def select_deck(self, i):
        d = self.state.decks[i]
        self.preview(Page(d.id, d.first))

    def focus_number(self):
        self.pause.emit()
        self.page.setFocus()
        self.page.selectAll()

    def select_number(self):
        if not self.track or self.decks.currentIndex() < 0:
            return
        d = self.state.decks[self.decks.currentIndex()]
        if self.page.value() >= d.first and self.displayed != Page(d.id, self.page.value()):
            self.preview(Page(d.id, self.page.value()))

    def step(self, delta, assign=False):
        d = self.state.decks[self.decks.currentIndex()]
        number = self.displayed.number + delta if self.displayed else d.first
        if d.first <= number <= d.last:
            self.preview(Page(d.id, number))
            if assign:
                self.assign()

    def preview(self, page):
        self.pause.emit()
        self.follow.setChecked(False)
        self.saves.setText(f"Previewing {self.name(page)}  ·  Follow video to return")
        self.show_page(page)

    def show_page(self, page):
        i = self.numbers[page.deck] - 1
        deck = self.state.decks[i]
        self.decks.setCurrentIndex(i)
        self.decks.setToolTip(str((self.track.folder / deck.path).resolve()))
        with QSignalBlocker(self.page):
            self.page.setSpecialValueText("")
            self.page.setRange(deck.first, deck.last)
            self.page.setValue(page.number)
        self.count.setText(f"/ {deck.count}")
        self.prev.setEnabled(page.number > deck.first)
        self.next.setEnabled(page.number < deck.last)
        self.locations = [i for i, v in enumerate(self.state.visits) if v.page == page]
        self.jump.setText(f"{len(self.locations)} visits" if len(self.locations) != 1 else "1 visit")
        self.jump.setEnabled(bool(self.locations))
        if page == self.displayed:
            self.page_ready(not self.image.page.isNull())
            return
        self.displayed = page
        try:
            if deck not in self.verified:
                deck.verify(self.track.folder)
                self.verified.add(deck)
            nearby = [n for n in (page.number+1, page.number-1) if deck.first <= n <= deck.last]
            self.image.render(self.track.folder / deck.path, page.number, nearby)
        except Exception as exc:
            self.image.display(message=str(exc))
            self.set_here.setEnabled(False)
            self.confirm.setEnabled(False)

    def enlarge(self):
        if self.image.page.isNull():
            return
        self.pause.emit()
        self.image.enlarge(f"{self.name(self.displayed)} · {self.decks.currentText()}")

    def page_visits(self):
        self.pause.emit()
        if len(self.locations) == 1:
            self.go(self.locations[0])
            return
        menu = QMenu(self)
        for i in self.locations:
            v = self.state.visits[i]
            menu.addAction(time_range(v.start, v.end), lambda checked=False, n=i: self.go(n))
        menu.exec(self.jump.mapToGlobal(self.jump.rect().bottomLeft()))
        menu.deleteLater()

    def go_time(self, t):
        self.follow.setChecked(True)
        self.current = None
        self.seek.emit(t)

    def go(self, i):
        self.go_time(self.state.visits[i].start)

    def next_review(self):
        n = len(self.state.visits)
        for offset in range(1, n+1):
            i = (self.current + offset) % n
            if self.state.visits[i].review:
                self.go(i)
                break

    def edit(self, operation):
        if self.job or not self.track:
            return
        try:
            operation()
        except Exception as exc:
            QMessageBox.warning(self, "Slide changes could not be saved", str(exc))
            return
        self.rebuild()

    def history(self, redo=False):
        self.edit(lambda: self.track.history(redo))

    def manage(self):
        self.pause.emit()
        dialog = DeckDialog(self, self.track)
        if not self.state.decks:
            dialog.choose()
            if not dialog.entries:
                dialog.deleteLater()
                return
        if dialog.exec():
            self.verified.clear()
            self.edit(lambda: self.track.change(self.state.configure(dialog.decks, self.state.crop)))
        dialog.deleteLater()

    def region(self):
        self.pause.emit()
        try:
            dialog = AreaDialog(self, self.video, self.stream, self.t, self.state.crop)
        except Exception as exc:
            QMessageBox.warning(self, "Could not capture video frame", str(exc))
            return
        if dialog.exec():
            self.edit(lambda: self.track.change(replace(self.state, crop=dialog.crop)))
        dialog.deleteLater()

    def assign(self, *, whole=False, blank=False):
        if not blank:
            self.page.interpretText()
        if self.job or (not blank and (self.displayed is None or self.image.page.isNull())):
            return
        self.pause.emit()
        page = None if blank else self.displayed
        self.edit(lambda: self.track.change(self.state.assign(self.t, page, whole=whole)))

    def menu(self):
        self.pause.emit()
        menu = QMenu(self)
        menu.addAction("No slide from here", lambda: self.assign(blank=True))
        menu.addAction("No slide for this visit", lambda: self.assign(whole=True, blank=True))
        v = self.state.visits[self.current]
        if v.manual:
            menu.addAction("Unlock for next scan", lambda:
                           self.edit(lambda: self.track.change(self.state.unlock(self.t))))
        if self.current:
            menu.addAction("Merge with previous visit", self.merge)
        menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        menu.deleteLater()

    def merge(self):
        visits = self.state.visits
        i = self.current
        joined = replace(visits[i-1], end=visits[i].end, manual=True, review="", score=0.)
        new = visits[:i-1] + (joined,) + visits[i+1:]
        self.edit(lambda: self.track.change(replace(self.state, visits=new)))

    def run(self):
        if self.job:
            self.cancel()
            return
        self.pause.emit()
        self.job = MatchJob(scan_video, self.video, self.stream, self.track)
        self.busy.emit(True)
        self.job.progress.connect(self.progress_changed)
        self.job.finished.connect(self.finished)
        self.progress_changed(0, "Checking original video")
        self.progress.show()
        self.match.setText("Cancel")
        for w in (self.pdfs, self.area, self.set_here, self.confirm, self.back, self.forward, self.more):
            w.setEnabled(False)
        self.job.start()

    def progress_changed(self, percent, text):
        self.progress.setValue(percent)
        self.progress.setFormat(f"{text}   {percent}%")

    def cancel(self):
        self.match.setEnabled(False)
        self.job.cancelled = True
        self.job.requestInterruption()

    def finished(self):
        job, self.job = self.job, None
        self.busy.emit(False)
        self.progress.hide()
        self.match.setText("Match video")
        for w in (self.match, self.pdfs, self.area, self.more):
            w.setEnabled(True)
        self.verified.clear()
        if job.result is not None and not job.cancelled:
            try:
                self.track.change(job.result)
            except Exception as exc:
                job.error = str(exc)
        self.rebuild()
        if job.error and not job.cancelled:
            QMessageBox.warning(self, "Slide match failed", job.error)
        job.deleteLater()

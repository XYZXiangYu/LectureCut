"""PDF selection, optional per-deck page limits and video presentation area."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QScrollArea,
    QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from lecturecut.ui.player_widgets import MINT, STYLE, button, move_video_option
from lecturecut.slides.slides import Deck, create_project


def row(parent, *widgets):
    layout = QHBoxLayout()
    layout.setSpacing(6)
    for widget in widgets:
        if widget is None:
            layout.addStretch()
        else:
            layout.addWidget(widget)
    parent.addLayout(layout)
    return layout


def note(message):
    label = QLabel(message, objectName="sub")
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


class NewSlidesDialog(QDialog):
    def __init__(self, parent, video=None, *, batch_videos=(), reserved=()):
        super().__init__(parent)
        self.batch_videos = batch_videos
        self.setWindowTitle("Match slides · Lecture Cut")
        self.setStyleSheet(STYLE + "QDialog {background:#101318;}")
        self.setMinimumWidth(530)
        self.paths = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(11)
        layout.addWidget(QLabel("Match slides to video", objectName="brand"))
        layout.addWidget(note("Works offline without a transcript. PDFs stay in their original locations."))
        self.video = QLineEdit(placeholderText="Choose a lecture video")
        self.folder = QLineEdit(placeholderText="New or empty project folder")
        self.pdfs = QLineEdit(placeholderText="One or more PDFs")
        self.pdfs.setReadOnly(True)
        if batch_videos:
            from lecturecut.pipeline import suggested_folder
            self.video.setText(str(batch_videos[0]))
            self.folder.setText(str(suggested_folder(batch_videos[0], reserved)))
            label = (batch_videos[0].name if len(batch_videos) == 1
                     else f"Use the same PDFs for all {len(batch_videos)} videos. Add another group for different decks.")
            layout.addWidget(note(label))
        else:
            row(layout, self.video, button("Video…", self.choose_video))
        row(layout, self.pdfs, button("PDFs…", self.choose_decks))
        if len(batch_videos) <= 1:
            row(layout, self.folder, button("Folder…", self.choose_folder))
        self.move_video = move_video_option()
        if not batch_videos:
            layout.addWidget(self.move_video)
        self.transcribe = QCheckBox("Transcribe with Gemini and match the transcript to slides")
        layout.addWidget(self.transcribe)
        layout.addWidget(note("Optional. Review audio upload and API usage before starting. "
                              "Leave unchecked to work offline."))
        layout.addWidget(note("All pages are eligible. You can limit the page range for each PDF in Slides."))
        row(layout, None, button("Cancel", self.reject),
            button("Add to queue" if batch_videos else "Create project", self.create, style="primary"))
        self.video.textChanged.connect(self.suggest)
        if video:
            self.video.setText(str(video))

    def suggest(self, value):
        from lecturecut.pipeline import suggested_folder
        if value.strip() and Path(value).is_file():
            self.folder.setText(str(suggested_folder(Path(value))))

    def choose_video(self):
        from lecturecut.ui.new_video import VIDEO_FILTER
        path, _ = QFileDialog.getOpenFileName(self, "Lecture video", self.video.text(), VIDEO_FILTER)
        if path:
            self.video.setText(path)

    def choose_decks(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Select slides", str(Path(self.video.text()).parent),
                                                 "Slides (*.pdf)")
        if paths:
            self.paths = paths
            names = ", ".join(Path(path).name for path in paths)
            self.pdfs.setText(names)
            self.pdfs.setToolTip("\n".join(paths))

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Empty project folder", self.folder.text())
        if path:
            self.folder.setText(path)

    def create(self):
        try:
            if not self.paths or not self.video.text().strip() or not self.folder.text().strip():
                raise ValueError("Select a video, at least one PDF and a project folder.")
            if self.batch_videos:
                self.accept()
                return
            self.project = create_project(self.video.text(), self.paths, self.folder.text())
            if self.move_video.isChecked():
                from lecturecut.pipeline import file_project_video
                file_project_video(self.video.text(), self.project,
                                   lambda msg: QMessageBox.warning(self, "Video move incomplete", msg))
        except Exception as exc:
            QMessageBox.warning(self, "Could not create project", str(exc))
            return
        self.accept()


class DeckDialog(QDialog):
    def __init__(self, parent, track):
        super().__init__(parent)
        self.folder = track.folder
        self.had_decks = bool(track.alignment.decks)
        self.entries = {}
        self.setWindowTitle("Lecture PDFs · Lecture Cut")
        self.setStyleSheet(STYLE + "QDialog, QScrollArea, #decks {background:#101318; border:none;}")
        self.resize(610, 380)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        layout.addWidget(QLabel("Lecture PDFs", objectName="brand"))
        layout.addWidget(note("Use the whole deck or limit the search to a range of PDF pages. "
                              "Skipped pages and returns to earlier decks are allowed. Add a moved PDF again to relink it."))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget(objectName="decks")
        scroll.setWidget(content)
        self.items = QVBoxLayout(content)
        self.items.setContentsMargins(0, 0, 6, 0)
        self.items.setAlignment(Qt.AlignTop)
        layout.addWidget(scroll, 1)
        for deck in track.alignment.decks:
            self.add(deck)
        layout.addWidget(note("After changing the search, run Match video. Confirmed intervals stay locked."))
        self.apply = button("Apply", self.accept, style="primary")
        self.apply.setEnabled(self.had_decks or bool(self.entries))
        row(layout, button("Add PDFs", self.choose, "new"), None, button("Cancel", self.reject), self.apply)

    def choose(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add slides", str(self.folder), "Slides (*.pdf)")
        for path in paths:
            try:
                self.add(Deck.read(path, self.folder))
            except Exception as exc:
                QMessageBox.warning(self, "Could not read PDF", f"{Path(path).name}\n{exc}")
        self.apply.setEnabled(self.had_decks or bool(self.entries))

    def add(self, deck):
        if deck.id in self.entries:
            prior, first, last, name, widget = self.entries[deck.id]
        else:
            widget = QWidget()
            line = QHBoxLayout(widget)
            line.setContentsMargins(0, 3, 0, 3)
            name = QLabel()
            name.setTextFormat(Qt.PlainText)
            name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            line.addWidget(name, 1)
            first, last = QSpinBox(), QSpinBox()
            for field, value, desc in ((first, deck.first, "First page"), (last, deck.last, "Last page")):
                field.setRange(1, deck.count)
                field.setValue(value)
                field.setAccessibleName(desc)
                field.setToolTip(desc)
                field.setFixedWidth(78)
            for w in (first, QLabel("–"), last, QLabel(f"/ {deck.count}"),
                      button("", lambda: self.remove(deck.id), "close", "Remove PDF", "flat")):
                line.addWidget(w)
            self.items.addWidget(widget)
        name.setText(Path(deck.path).name)
        name.setToolTip(str((self.folder / deck.path).resolve()))
        self.entries[deck.id] = (deck, first, last, name, widget)

    def remove(self, key):
        self.entries.pop(key)[-1].deleteLater()
        self.apply.setEnabled(self.had_decks or bool(self.entries))

    def accept(self):
        self.decks = []
        for deck, first, last, _, _ in self.entries.values():
            if first.value() > last.value():
                QMessageBox.warning(self, "Invalid range", "First page must be at or before the last page.")
                return
            self.decks.append(replace(deck, first=first.value(), last=last.value()))
        super().accept()


class Area(QWidget):
    def __init__(self, frame, crop):
        super().__init__()
        h, w = frame.shape
        self.image = QImage(frame.data, w, h, frame.strides[0], QImage.Format_Grayscale8).copy()
        self.setFixedSize(w, h)
        self.setCursor(Qt.CrossCursor)
        self.point = None
        self.selection = QRect()
        if crop:
            x, y, r, b = crop
            self.selection = QRect(round(w*x), round(h*y), round(w*(r-x)), round(h*(b-y)))

    def paintEvent(self, _):
        p = QPainter(self)
        p.drawImage(0, 0, self.image)
        if self.selection.isValid():
            p.fillRect(self.selection, QColor(94, 228, 197, 45))
            p.setPen(QPen(QColor(MINT), 2))
            p.drawRect(self.selection)

    def mousePressEvent(self, event):
        self.point = event.position().toPoint()
        self.selection = QRect()
        self.update()

    def mouseMoveEvent(self, event):
        if self.point is not None:
            # QRect.normalized() loses both endpoints for a reverse drag.
            point = event.position().toPoint()
            x, right = sorted((self.point.x(), point.x()))
            y, bottom = sorted((self.point.y(), point.y()))
            self.selection = QRect(x, y, right-x+1, bottom-y+1).intersected(self.rect())
            self.update()

    def mouseReleaseEvent(self, event):
        self.mouseMoveEvent(event)
        self.point = None


class AreaDialog(QDialog):
    def __init__(self, parent, video, stream, t, crop):
        super().__init__(parent)
        from lecturecut.slides.slide_match import video_frames
        self.setWindowTitle("Presentation area · Lecture Cut")
        self.setStyleSheet(STYLE + "QDialog {background:#101318;}")
        frame = next(video_frames(video, stream, still=t), None)
        if frame is None:
            raise ValueError("Seek to a visible slide first.")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Drag around the slide, then run Match video again.", objectName="title"))
        self.area = Area(frame, crop)
        layout.addWidget(self.area)
        row(layout, button("Use automatic detection", self.reset), None, button("Cancel", self.reject),
            button("Use selection", self.choose, style="primary"))

    def reset(self):
        self.crop = ()
        self.accept()

    def choose(self):
        r, w, h = self.area.selection, self.area.width(), self.area.height()
        if min(r.width(), r.height()) < 36:
            QMessageBox.warning(self, "Selection too small", "Drag around the entire slide.")
            return
        self.crop = (r.x()/w, r.y()/h, (r.right()+1)/w, (r.bottom()+1)/h)
        self.accept()

"""Preview and export local edits from the original recording."""

from __future__ import annotations

import argparse
import hashlib
import locale
import os
import sys
import time
from bisect import bisect_right
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSettings, QSignalBlocker, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox,
    QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListView, QMainWindow, QMessageBox,
    QDialog, QLayout, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QSlider, QSplitter, QVBoxLayout, QWidget,
)

from lecturecut.gemini.decisions import sentences
from lecturecut.ui.explanation_panel import ExplanationPanel
from lecturecut.ui.key_dialog import manage_key
from lecturecut.ui.new_video import AdvancedExportSettings, NewVideoDialog, ProjectDialog, silence_controls
from lecturecut.paths import APP_ROOT
from lecturecut.pipeline import output_options
from lecturecut.ui.player_widgets import (
    AMBER, MINT, SOFT, STYLE, VIOLET, RowPainter, Rows, Ruler, button, icon, stamp, time_range,
)
from lecturecut.editing.preview import ReviewSession, merge_silence_rows
from lecturecut.ui.study_view import StudyView
from lecturecut.editing.render import export_paths, export_timeline
from lecturecut.editing.semantic import is_semantic
from lecturecut.ui.slide_panel import PageCache, SlidePanel
from lecturecut.subtitles.subtitle_builder import WordTiming, group_words_into_cues, transcript_text


@dataclass(frozen=True)
class Audition:
    key: str
    ids: tuple[str, ...]
    stop: float
    return_source: float
    return_original: bool
    return_running: bool


class ExportDialog(QDialog):
    def __init__(self, parent, suggested, options):
        super().__init__(parent)
        self.setWindowTitle("Export · Lecture Cut")
        self.setStyleSheet(STYLE + """
            QDialog {background:#101318;}
            QSpinBox {background:#12171f; border:1px solid #343d4b; padding:6px; border-radius:7px;}
        """)
        self.folder = suggested.parent
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SetFixedSize)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        layout.addWidget(label("Export current edit", "brand"))
        layout.addWidget(label("MP4 video and matching SRT and VTT subtitles", "sub"))
        row = QHBoxLayout()
        self.destination = QLineEdit(str(suggested))
        self.destination.setMinimumWidth(440)
        self.destination.setAccessibleName("MP4 destination")
        row.addWidget(self.destination, 1)
        row.addWidget(button("Browse", self.browse, "open"))
        layout.addLayout(row)
        self.advanced = AdvancedExportSettings(options["preset"], options["crf"])
        layout.addWidget(self.advanced)
        footer = QHBoxLayout()
        footer.addStretch()
        footer.addWidget(button("Cancel", self.reject))
        start = button("Export", self.accept, "export", style="primary", color="#10322d")
        start.setDefault(True)
        self.destination.textChanged.connect(lambda text: start.setEnabled(bool(text.strip())))
        footer.addWidget(start)
        layout.addLayout(footer)
        self.destination.setSelection(len(str(suggested)) - len(suggested.name), len(suggested.stem))

    def browse(self):
        file, _ = QFileDialog.getSaveFileName(self, "Export current edit", str(self.target()),
                                               "MP4 video (*.mp4)", options=QFileDialog.DontConfirmOverwrite)
        if file:
            self.destination.setText(file)

    def target(self):
        name = self.destination.text().strip()
        return (self.folder / (name if name.lower().endswith(".mp4") else name + ".mp4")).with_suffix(".mp4")


class ExportJob(QThread):
    progress = Signal(int, str)

    def __init__(self, session, target, encoding):
        super().__init__()
        self.path = session.path
        self.data = deepcopy(session.data)
        self.data.setdefault("output", {}).update(encoding)
        self.target = target
        self.error = None
        self.cancelled = False

    def report(self, percent, stage):
        if self.isInterruptionRequested():
            raise InterruptedError("Export cancelled")
        self.progress.emit(percent, stage)

    def run(self):
        try:
            export_timeline(self.path, self.data, self.target, progress=self.report, **output_options(self.data))
        except InterruptedError:
            self.cancelled = True
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__


def label(text="", name=""):
    widget = QLabel(text)
    widget.setObjectName(name)
    widget.setTextFormat(Qt.PlainText)
    return widget


def box(vertical=False, margin=0, spacing=8, name=""):
    widget = QFrame()
    widget.setObjectName(name)
    layout = QVBoxLayout(widget) if vertical else QHBoxLayout(widget)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(spacing)
    return widget, layout


def tabs(names, fn):
    panel, layout = box(spacing=3)
    group = QButtonGroup(panel)
    for i, name in enumerate(names):
        b = button(name, lambda checked, n=i: fn(n), style="tab")
        b.setCheckable(True)
        group.addButton(b, i)
        layout.addWidget(b, 1)
    group.button(0).setChecked(True)
    return panel, group


def slider(low, high, value):
    bar = QSlider(Qt.Horizontal)
    bar.setRange(low, high)
    bar.setValue(value)
    bar.setCursor(Qt.PointingHandCursor)
    bar.setFocusPolicy(Qt.NoFocus)
    return bar


def backend(window_id, options):
    if os.name == "nt":
        local = Path(sys.prefix) / "libmpv"
        if local.is_dir():
            os.environ["PATH"] = str(local) + os.pathsep + os.environ["PATH"]
    import mpv

    locale.setlocale(locale.LC_NUMERIC, "C")
    return mpv.MPV(wid=str(int(window_id)), config=False, load_scripts=False, osc=False,
                   input_default_bindings=False, input_vo_keyboard=False, sub_auto="no", sid="no",
                   audio_file_auto="no", keep_open=True, pause=True, audio_buffer=.04,
                   # Independent seeks can jump to the NEXT keyframe on fragmented MP4s.
                   demuxer_lavf_o="seek_streams_individually=0",
                   osd_align_x="center", osd_align_y="bottom", osd_font_size=32,
                   osd_margin_y=26, osd_border_style="background-box",
                   osd_back_color="#C010141D", osd_border_size=2, **options)


class Player(QMainWindow):
    def __init__(self, path: Path, *, mpv_options=None, preferences=None):
        super().__init__()
        self.preferences = preferences
        self.session = ReviewSession(path)
        self.setWindowIcon(icon("logo", MINT))
        self.setMinimumSize(980, 640)
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1440, int(screen.width()*.92)), min(950, int(screen.height()*.91)))
        self.last_jump = None
        self.audition = None
        self.original = False
        self.export_job = None
        self.close_after_export = False
        self.position = 0.
        self.running = False
        self.at_end = False
        self.caption = ""
        self._closed = False
        self._loading = None
        self._ui()
        self._shortcuts()
        self.throttle = QTimer(self, singleShot=True, interval=130)
        self.throttle.timeout.connect(self.apply_threshold)
        self.mpv = backend(self.surface.winId(), mpv_options or {})
        self.mpv.volume = self.volume.value()
        self.timer = QTimer(self, interval=16, timerType=Qt.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.start_session()
        if self.explanations.ready and not self.explanations.track.stale:
            self.open_study()
        self.timer.start()

    @property
    def clock(self):
        return self.session.clock

    def _ui(self):
        self.setStyleSheet(STYLE)
        root, outer = box(True, spacing=0, name="root")
        self.setCentralWidget(root)
        self.header, head = box(name="top")
        head.setContentsMargins(19, 10, 18, 10)
        brand = label()
        brand.setPixmap(icon("logo", MINT).pixmap(29, 27))
        head.addWidget(brand)
        head.addWidget(label("Lecture Cut", "brand"))
        div = QFrame(objectName="divider")
        div.setFixedSize(1, 21)
        head.addSpacing(9)
        head.addWidget(div)
        head.addSpacing(9)
        self.title = label("", "sub")
        self.title.setMinimumWidth(60)
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        head.addWidget(self.title, 1)
        self.status = label("", "sub")
        head.addWidget(self.status)
        self.study_btn = button("Study slides", self.open_study, "slides", "Read slides and rewatch explanations",
                                "primary", "#10322d")
        head.addWidget(self.study_btn)
        head.addSpacing(5)
        self.undo = button("", lambda: self.history(False), "undo", "Undo   Ctrl+Z", "flat")
        self.redo = button("", lambda: self.history(True), "redo", "Redo   Ctrl+Y", "flat")
        head.addWidget(self.undo)
        head.addWidget(self.redo)
        self.key_btn = button("", lambda: manage_key(self), "key", "Gemini API key   Ctrl+K", "flat")
        head.addWidget(self.key_btn)
        self.new_btn = button("New project", self.new_video, "new", "New project   Ctrl+N")
        head.addWidget(self.new_btn)
        head.addWidget(button("Open", self.open_file, "open", "Open project   Ctrl+O"))
        self.files_btn = button("Open folder", self.project_folder, "open", "Show TXT, SRT, VTT and project files")
        self.create_btn = button("Create edit", self.create_edit, "cut", "Reuse the saved transcript",
                                 "primary", "#10322d")
        head.addWidget(self.files_btn)
        head.addWidget(self.create_btn)
        self.save_btn = button("Save timeline", self.save, "save", "Save changes   Ctrl+S")
        head.addWidget(self.save_btn)
        self.export_btn = button("Export", self.export_video, "export",
                                 "Export current edit as MP4, SRT and VTT   Ctrl+E", "primary", "#0c312b")
        head.addWidget(self.export_btn)
        outer.addWidget(self.header)

        self.export_strip, row = box(name="top")
        row.setContentsMargins(19, 6, 18, 8)
        self.export_label = label()
        self.export_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.export_label, 2)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        row.addWidget(self.progress, 2)
        self.percent = label("", "stamp")
        self.percent.setMinimumWidth(42)
        row.addWidget(self.percent)
        self.cancel_btn = button("Cancel", self.cancel_export)
        self.folder_btn = button("Open folder", self.show_export_folder, "open")
        self.dismiss_btn = button("", self.export_strip.hide, "close", "Dismiss", "flat")
        for b in (self.cancel_btn, self.folder_btn, self.dismiss_btn):
            row.addWidget(b)
        outer.addWidget(self.export_strip)
        self.export_strip.hide()

        self.split = QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(14)
        body, layout = box(margin=16)
        layout.addWidget(self.split)
        self.study = StudyView()
        self.study.hide()
        self.study.replay.connect(self.rewatch)
        self.study.leave.connect(self.leave_study)
        layout.addWidget(self.study)
        outer.addWidget(body, 1)
        main, left = box(True, spacing=9)
        self.split.addWidget(main)
        self.compare, row = box()
        modes, self.mode = tabs(["Edited", "Original"], self.switch)
        modes.setFixedWidth(185)
        row.addWidget(modes)
        row.addStretch()
        self.stats = label("", "saved")
        row.addWidget(self.stats)
        left.addWidget(self.compare)
        self.surface = QWidget()
        self.surface.setAttribute(Qt.WA_NativeWindow)
        self.surface.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.surface.setStyleSheet("background:black;")
        self.surface.setMinimumSize(470, 240)
        left.addWidget(self.surface, 1)
        self.audio_caption = label("")
        self.audio_caption.setAlignment(Qt.AlignCenter)
        self.audio_caption.setWordWrap(True)
        self.audio_caption.setStyleSheet("background:#171b22; font-size:22px; padding:24px;")
        left.addWidget(self.audio_caption, 1)
        self.ruler = Ruler()
        self.ruler.seek.connect(self.seek)
        left.addWidget(self.ruler)
        controls, row = box(spacing=6)
        self.play_btn = button("", self.play, "play", "Play / pause   Space", "play", "#10322d")
        self.play_btn.setFixedSize(40, 40)
        row.addWidget(self.play_btn)
        for seconds, glyph in [(-5, "back"), (5, "forward")]:
            row.addWidget(button("", lambda _, s=seconds: self.step(s), glyph, f"Seek {seconds:+d} seconds", "flat"))
        self.time_label = label("", "stamp")
        row.addWidget(self.time_label)
        row.addStretch()
        self.speed = QComboBox()
        self.speed.addItems(["0.5×", "0.75×", "1×", "1.25×", "1.5×", "1.75×", "2×"])
        self.speed.setCurrentIndex(2)
        self.speed.setFocusPolicy(Qt.NoFocus)
        self.speed.setToolTip("Playback speed")
        self.speed.currentTextChanged.connect(self.update_speed)
        self.applied_speed = None
        self.boost_window = None
        row.addWidget(self.speed)
        self.sound = button("", self.toggle_mute, "volume", "Mute   M", "flat")
        row.addWidget(self.sound)
        self.volume = slider(0, 100, 75)
        self.volume.setMaximumWidth(86)
        self.volume.setMinimumWidth(46)
        self.volume.setToolTip("Volume")
        self.volume.valueChanged.connect(self.set_volume)
        row.addWidget(self.volume)
        self.cc = button("", self.captions, "captions", "Subtitles   C", "flat")
        self.cc.setCheckable(True)
        self.cc.setChecked(True)
        row.addWidget(self.cc)
        row.addWidget(button("", self.fullscreen, "full", "Full screen   F", "flat"))
        left.addWidget(controls)

        self.panel, panel = box(True, 12, 8, "panel")
        silence_line, row = box()
        self.silence_mode, self.silence_speed = silence_controls()
        row.addWidget(label("Silences", "sub"))
        row.addWidget(self.silence_mode)
        row.addWidget(self.silence_speed)
        row.addStretch()
        self.silence_mode.currentIndexChanged.connect(self.apply_silence)
        self.silence_speed.valueChanged.connect(self.apply_silence)
        panel.addWidget(silence_line)
        self.semantic_line, row = box()
        self.semantic = QCheckBox("AI speech cuts")
        self.semantic.setToolTip("Use transcript scores to skip filler, retakes, troubleshooting, chatter and tangents.")
        self.semantic.clicked.connect(lambda on: self.change(enabled=on))
        row.addWidget(self.semantic)
        row.addSpacing(6)
        row.addWidget(label("Threshold", "sub"))
        self.threshold = slider(0, 1000, 950)
        self.threshold.setToolTip("Higher confidence keeps more speech")
        self.threshold.valueChanged.connect(self.threshold_moved)
        self.threshold.sliderReleased.connect(self.apply_threshold)
        row.addWidget(self.threshold, 1)
        self.number = QDoubleSpinBox()
        self.number.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.number.setAlignment(Qt.AlignCenter)
        self.number.setFixedWidth(66)
        self.number.setRange(0., 1.)
        self.number.setDecimals(3)
        self.number.setSingleStep(.01)
        self.number.setKeyboardTracking(False)
        self.number.setToolTip("Minimum combined probability of cutting a sentence")
        self.number.valueChanged.connect(lambda v: self.threshold.setValue(round(v*1000)))
        self.number.editingFinished.connect(self.apply_threshold)
        row.addWidget(self.number)
        panel.addWidget(self.semantic_line)
        self.footer, row = box(spacing=12)
        self.silence_count = label()
        self.ai_count = label()
        self.silence_count.setStyleSheet(f"color:{AMBER};")
        self.ai_count.setStyleSheet(f"color:{VIOLET};")
        row.addWidget(self.silence_count)
        row.addWidget(self.ai_count)
        row.addStretch()
        self.recover = button("Restore last skip   R", self.restore_last, "replay", "Restore and replay the last jump   R")
        row.addWidget(self.recover)
        panel.addWidget(self.footer)
        left.addWidget(self.panel)
        self._inspector()
        self.page_cache = PageCache(self)
        for view in (self.study.image, self.slides.image, self.explanations.image):
            view.cache = self.page_cache
        left.addWidget(self.slides.footer)
        left.addWidget(self.explanations.footer)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        self.split.setSizes([940, 365])

    def _inspector(self):
        self.inspector, aside = box(True, 12, 8, "review")
        self.inspector.setMinimumWidth(310)
        self.split.addWidget(self.inspector)
        self.sections, self.section = tabs(["Transcript", "Slides", "Explanations"], self.select_section)
        aside.addWidget(self.sections)
        self.slides = SlidePanel()
        self.slides.seek.connect(self.slide_seek)
        self.slides.pause.connect(lambda: self.set_running(False))
        aside.addWidget(self.slides, 1)
        self.explanations = ExplanationPanel()
        self.explanations.seek.connect(self.slide_seek)
        self.explanations.play.connect(self.preview_explanation)
        self.explanations.pause.connect(lambda: self.set_running(False))
        self.explanations.show_slides.connect(lambda: self.select_section(1))
        self.explanations.request_transcription.connect(self.transcribe_slides)
        self.explanations.matched.connect(self.open_study)
        self.explanations.busy.connect(self.study_btn.setDisabled)
        self.slides.busy.connect(self.study_btn.setDisabled)
        self.slides.busy.connect(self.section.button(2).setDisabled)
        self.explanations.busy.connect(self.section.button(1).setDisabled)
        aside.addWidget(self.explanations, 1)
        self.transcript_view, panel = box(True, spacing=10)
        aside.addWidget(self.transcript_view, 1)
        heading, row = box()
        row.addWidget(button("Full text", self.show_text, tip="Read and copy the full original transcript"))
        row.addStretch()
        self.filter = QComboBox()
        self.filter.addItems(["Everything", "Silence cuts", "AI speech cuts", "Restored", "Needs review",
                              "All active cuts", "All decisions"])
        self.filter.currentIndexChanged.connect(self.refilter)
        self.filter.setFocusPolicy(Qt.NoFocus)
        self.filter.setToolTip("Filter the transcript and cut markers")
        row.addWidget(self.filter)
        panel.addWidget(heading)
        self.search = QLineEdit()
        self.search.addAction(icon("search", SOFT), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Find text, time, reason or cut ID")
        self.search.textChanged.connect(self.refilter)
        panel.addWidget(self.search)
        self.clocks, row = box()
        row.setContentsMargins(16, 0, 23, 0)
        edited = label("Edited", "sub")
        edited.setStyleSheet(f"color:{MINT};")
        edited.setToolTip("Time in the edit. Removed passages show the jump point.")
        row.addWidget(edited)
        row.addStretch()
        row.addWidget(label("Original", "sub"))
        panel.addWidget(self.clocks)
        self.rows = Rows()
        self.list = QListView()
        self.list.setModel(self.rows)
        self.list.setItemDelegate(RowPainter(self.list))
        self.list.setMouseTracking(True)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.selectionModel().currentChanged.connect(self.actions)
        self.list.doubleClicked.connect(self.double_clicked_row)
        self.list.clicked.connect(self.clicked_row)
        panel.addWidget(self.list, 1)
        self.empty = label("No matching segments", "sub")
        self.empty.setAlignment(Qt.AlignCenter)
        panel.addWidget(self.empty, 1)
        self.details, lines = box(True, spacing=3)
        timing, row = box(spacing=4)
        self.edited_range = label("", "sub")
        self.edited_range.setStyleSheet(f"color:{MINT};")
        self.edited_range.setToolTip("Edited time")
        self.original_range = label("", "sub")
        self.original_range.setToolTip("Original time")
        row.addWidget(self.edited_range)
        row.addStretch()
        row.addWidget(self.original_range)
        lines.addWidget(timing)
        self.info = label("", "sub")
        self.info.setAlignment(Qt.AlignCenter)
        self.info.setWordWrap(True)
        self.info.setMaximumHeight(76)
        lines.addWidget(self.info)
        panel.addWidget(self.details)
        self.copy_btn = button("Copy full transcript", self.copy_text, "copy")
        panel.addWidget(self.copy_btn)
        previews, row = box(spacing=6)
        self.edit_btn = button("Play edit", lambda: self.preview_selected(False), "play",
                               "Hear how the edit sounds across this segment")
        self.preview_btn = button("Play original", lambda: self.preview_selected(True), "play",
                                  "Listen to the complete excerpt before deciding")
        row.addWidget(self.edit_btn, 1)
        row.addWidget(self.preview_btn, 1)
        panel.addWidget(previews)
        buttons, row = box(spacing=6)
        self.restore_btn = button("Restore", self.toggle_selected, "undo", "Toggle this cut")
        self.auto_btn = button("Use threshold", self.auto_selected, "auto", "Clear the manual decision")
        row.addWidget(self.restore_btn, 1)
        row.addWidget(self.auto_btn)
        panel.addWidget(buttons)

    def select_section(self, index):
        if self.audio_only:
            index = 0
        elif self.slides_only and not index:
            index = 1
        if not self.section.button(int(index)).isEnabled():
            return
        show = bool(index)
        self.inspector.setMinimumWidth(391 if show else 310)
        self.undo.setVisible(not show and not self.transcript_only)
        self.redo.setVisible(not show and not self.transcript_only)
        self.section.button(int(index)).setChecked(True)
        self.transcript_view.setVisible(not show)
        self.slides.setVisible(index == 1)
        self.slides.footer.setVisible(index == 1 and not self.isFullScreen())
        self.explanations.setVisible(index == 2)
        self.explanations.footer.hide()
        self.panel.setVisible(not show and not self.transcript_only and not self.isFullScreen())
        if index == 1:
            self.slides.sync(self.source_position(), force=True)
        elif index == 2:
            self.explanations.refresh(self.source_position())
            self.study_btn.setVisible(bool(self.slides.track and self.slides.state.decks))
        self.split.setSizes([650, 540] if show else [940, 365])

    @property
    def matching(self):
        return self.slides.job or self.explanations.job

    def preview_explanation(self, start, end):
        prior = self.audition
        if prior and prior.key == "explanation":
            self.finish_preview()
            return
        trial = Audition("explanation", (), end + .25,
                         prior.return_source if prior else self.source_position(),
                         prior.return_original if prior else self.original,
                         prior.return_running if prior else self.running)
        self.load(start, True, True, trial)

    def show_study(self, reading):
        if reading:
            self.set_running(False)
        self.split.setVisible(not reading)
        self.header.setVisible(not reading and not self.isFullScreen())
        self.study.setVisible(reading)
        self.study_btn.setText("Study slides")

    def open_study(self):
        if self.matching:
            return
        if self.audition and self.audition.key == "study":
            self.finish_preview()
            return
        self.select_section(2)
        if not self.explanations.ready:
            return
        if self.explanations.track.stale:
            QMessageBox.information(self, "Rematch needed", "Rematch the transcript to update the slide assignments.")
            return
        if self.audition:
            self.finish_preview()
        try:
            self.study.bind(self.explanations, self.source_position())
        except (ValueError, KeyError, TypeError, OSError) as exc:
            QMessageBox.warning(self, "Could not open study slides", str(exc))
            return
        self.show_study(True)

    def leave_study(self):
        self.show_study(False)
        self.select_section(2)
        if self.study.current is not None:
            self.explanations.go(self.study.current)
        else:
            page = self.study.pages[self.study.pick.currentIndex()]
            combo = self.explanations.filter
            combo.setCurrentIndex(next(i for i in range(combo.count()) if combo.itemData(i) == page))
            self.explanations.filter_changed()

    def rewatch(self, start, end):
        self.show_study(False)
        trial = Audition("study", (), end + .25, start, self.original, False)
        self.load(start, True, True, trial)

    def section_history(self, redo):
        if self.section.checkedId() == 2:
            self.explanations.history(redo)
        elif self.section.checkedId() == 1:
            self.slides.history(redo)
        else:
            self.history(redo)

    def slide_seek(self, source):
        # A visit can be completely cut. Always show the exact source in that case.
        original = self.original or abs(self.clock.source_time(self.clock.edited_time(source)) - source) > .001
        self.load(source, original, False)

    def slide_key(self, fn):
        if self.slides.isVisible() and self.slides.track and self.slides.state.decks:
            fn()

    def find_text(self):
        if not self.slides_only and not self.isFullScreen():
            self.select_section(0)
            self.search.setFocus()

    def _shortcuts(self):
        keys = {"Space": self.play, "Left": lambda: self.step(-5), "Right": lambda: self.step(5),
                "R": self.restore_last, "F": self.fullscreen, "M": self.toggle_mute, "C": self.cc.click,
                "Ctrl+S": self.save, "Ctrl+O": self.open_file, "Escape": self.escape,
                "Ctrl+Z": lambda: self.section_history(False), "Ctrl+Y": lambda: self.section_history(True),
                "Ctrl+F": self.find_text, "Ctrl+E": self.export_video, "Ctrl+N": self.new_video,
                "Alt+Right": lambda: self.slide_key(lambda: self.slides.step(1, assign=True)),
                "Alt+Left": lambda: self.slide_key(lambda: self.slides.step(-1, assign=True)),
                "Alt+G": lambda: self.slide_key(self.slides.focus_number),
                "Alt+Return": lambda: self.explanations.toggle_lock() if self.explanations.isVisible()
                              else self.slide_key(lambda: self.slides.assign(whole=True)),
                "Alt+B": lambda: self.slide_key(lambda: self.slides.assign(blank=True)),
                "Alt+Down": lambda: self.explanations.next_review() if self.explanations.isVisible()
                            else self.slide_key(self.slides.next_review),
                "Ctrl+K": self.key_btn.click}
        for key, fn in keys.items():
            QShortcut(QKeySequence(key), self, activated=lambda k=key, action=fn: self.shortcut(k, action))

    def shortcut(self, key, action):
        if self.study.isHidden() or key in ("Ctrl+O", "Ctrl+N"):
            action()
        elif key in ("Left", "Right"):
            self.study.step(1 if key == "Right" else -1)
        elif key == "Escape":
            self.leave_study()

    def remember_position(self):
        if self.preferences is None:
            return
        if not self.study.isHidden() and self.study.current is not None:
            source = self.explanations.track.starts[self.explanations.state.passages[self.study.current].start]
        elif self.audition:
            source = self.audition.return_source
        else:
            source = 0. if self.at_end else self.source_position()
        self.preferences.setValue(self.resume_key, source)
        self.preferences.sync()

    @property
    def resume_key(self):
        # Edits change the timeline checksum. Only a different recording or
        # timeline path should get a separate position.
        identity = os.path.normcase(str(self.session.path)) + "\0" + self.session.data["source"]["sha256"]
        return "positions/" + hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def resume_position(self):
        if self.preferences is None:
            return 0.
        try:
            source = float(self.preferences.value(self.resume_key, 0.))
        except (TypeError, ValueError, OverflowError):
            return 0.
        return source if 0 < source < self.clock.original else 0.

    def start_session(self, source=None):
        self.throttle.stop()
        self.page_cache.reset()
        self.show_study(False)
        self.slides_only = self.session.data.get("stage") == "slides"
        self.transcript_only = self.slides_only or self.session.data.get("stage") == "transcript"
        self.audio_only = self.session.data["source"].get("video_stream", 0) is None
        self.audio_caption.setVisible(self.audio_only)
        self.surface.setVisible(not self.audio_only)
        for widget in (self.undo, self.redo, self.save_btn, self.export_btn, self.filter,
                       self.clocks, self.details, self.edit_btn):
            widget.setVisible(not self.transcript_only)
        for widget in (self.create_btn, self.copy_btn):
            widget.setVisible(self.transcript_only and not self.slides_only)
        self.files_btn.setVisible(self.transcript_only)
        self.cc.setVisible(not self.slides_only)
        self.sections.setVisible(not self.audio_only)
        self.section.button(0).setVisible(not self.slides_only)
        self.slides.open(self.session)
        self.explanations.open(self.session, self.slides.track)
        self.study_btn.setVisible(bool(self.slides.track and self.slides.state.decks))
        self.search.setPlaceholderText("Find text or time" if self.transcript_only else "Find text, time, reason or cut ID")
        self.compare.setVisible(not self.transcript_only and not self.isFullScreen())
        self.panel.setVisible(not self.transcript_only and not self.isFullScreen())
        self.last_jump = self.audition = None
        self.title.setText(self.session.source.name)
        self.title.setToolTip(str(self.session.path))
        self.setWindowTitle(f"{self.session.source.stem}  ·  Lecture Cut")
        self.rows.replace([])
        self.rows.current = None
        with QSignalBlocker(self.search), QSignalBlocker(self.filter):
            self.filter.setCurrentIndex(0)
            self.search.clear()
        self._prepare_text()
        if source is None:
            source = self.resume_position()
        self.original = False
        self.position = self.clock.edited_time(source)
        self.select_section(2 if self.explanations.ready else
                            int(self.slides_only or bool(self.slides.track and self.slides.state.decks)))
        self.sync_edit()
        self.load(source, False, False)
        if self.preferences is not None:
            self.preferences.setValue("lastTimeline", str(self.session.path))
            self.preferences.sync()

    def _prepare_text(self):
        self.subs = []
        self.lines = {}
        words = self.session.data["words"]
        layout = output_options(self.session.data)["subtitle_settings"]
        if self.slides_only:
            lines = []
        elif self.transcript_only:
            # Use the same boundaries as transcript.srt, across sentence breaks.
            lines = [dict(id="transcript", word_start=0, word_end=len(words), text="")]
            layout["media_duration"] = self.clock.original
        else:
            lines = sentences(words)
        for line in lines:
            key = "sem_" + line["id"]
            tokens = [WordTiming(**w) for w in words[line["word_start"]:line["word_end"]]]
            cues = group_words_into_cues(tokens, **layout)
            self.lines[key] = (line["text"], cues)
            for cue in cues:
                self.subs.append((cue.start, cue.end, key, cue.text))
        self.subs.sort()
        self.sub_starts = [s[0] for s in self.subs]
        self.ordered = sorted(self.session.cuts.values(), key=lambda c: c["start_frame"])
        self.frame_rate = float(self.clock.fps)

    def sync_edit(self):
        s = self.session
        speed = self.clock.silence_speed
        with QSignalBlocker(self.silence_mode), QSignalBlocker(self.silence_speed):
            self.silence_mode.setCurrentIndex(int(bool(speed)))
            self.silence_speed.setVisible(bool(speed))
            if speed:
                self.silence_speed.setValue(speed)
        self.semantic_line.setVisible(s.settings is not None)
        if s.settings:
            with QSignalBlocker(self.number), QSignalBlocker(self.threshold):
                self.number.setValue(s.settings["threshold"])
                self.threshold.setValue(round(s.settings["threshold"] * 1000))
            self.semantic.setChecked(s.settings["enabled"])
            for w in (self.threshold, self.number):
                w.setEnabled(s.settings["enabled"])
        active = [c for c in self.ordered if c["enabled"]]
        self.hidden = {c["id"] for c in active if is_semantic(c)}
        self.silence_count.setText(f"●  {len(active)-len(self.hidden)} silence")
        self.ai_count.setText(f"●  {len(self.hidden)} AI speech cuts")
        self.stats.setText(f"{stamp(self.clock.original-self.clock.duration)} saved   ·   {len(active)} edits")
        self.undo.setEnabled(bool(s.undo_stack))
        self.redo.setEnabled(bool(s.redo_stack))
        self.status.setText("Transcript ready" if self.transcript_only else "Unsaved changes" if s.dirty else "Saved")
        if self.slides_only:
            self.status.setText("Slide project")
        self.save_btn.setEnabled(s.dirty)
        self.refilter()
        self.sync_ruler()
        self.sync_restore()

    def sync_ruler(self):
        self.ruler.duration = self.total()
        self.ruler.marks = []
        for cut in self.ordered:
            if cut["enabled"]:
                a = cut["start_frame"]/self.frame_rate
                b = cut["end_frame"]/self.frame_rate
                if not self.original:
                    a, b = self.clock.edited_time(a), self.clock.edited_time(b)
                self.ruler.marks.append((a, b, is_semantic(cut)))
        self.ruler.update()

    def threshold_moved(self, value):
        with QSignalBlocker(self.number):
            self.number.setValue(value/1000)
        self.throttle.start()

    def apply_threshold(self):
        if self.number.hasFocus():
            self.number.interpretText()
        self.throttle.stop()
        if self.session.settings and self.threshold.isEnabled():
            value = self.threshold.value()/1000
            if value != self.session.settings["threshold"]:
                self.change(threshold=value)

    def selected(self):
        idx = self.list.currentIndex()
        return self.rows.rows[idx.row()] if idx.isValid() and idx.row() < len(self.rows.rows) else None

    def refilter(self):
        if not hasattr(self, "ordered"):
            return
        old = self.selected()
        old_index = self.list.currentIndex().row()
        query = self.search.text().strip().casefold()
        mode = self.filter.currentIndex()
        rows = []

        def append(key, index, start, end, text, label, *, active=False, silence=False,
                   restored=False, review=False):
            edited_start = self.clock.edited_time(start)
            if query and query not in f"{text} {label} {key} {stamp(edited_start)} {stamp(start)}".casefold():
                return
            rows.append(dict(id=key, ids=(key,), uid=(key, index), start=start, end=end, text=text, label=label,
                             transcript_only=self.transcript_only,
                             edited_start=edited_start, edited_end=self.clock.edited_time(end),
                             active=active, silence=silence, restored=restored, review=review))

        # In the complete transcript, replace a removed sentence with one block,
        # regardless of how many captions made up that sentence.
        if mode == 0:
            for key, (_, cues) in self.lines.items():
                if key in self.hidden:
                    continue
                c = self.session.cuts.get(key)
                restored = bool(c and c["manual_override"] is False)
                review = self.needs_review(c)
                label = "Restored" if restored else "Needs review" if review else ""
                for i, cue in enumerate(cues):
                    append(key, i, cue.start, cue.end, cue.text.replace("\n", " "), label,
                           restored=restored, review=review)

        for c in self.ordered:
            key = c["id"]
            ai = is_semantic(c)
            active = c["enabled"]
            restored = c["manual_override"] is False if ai else not active
            review = self.needs_review(c)
            if not (active or not ai, active and not ai, active and ai, restored,
                    review, active, True)[mode]:
                continue
            start = c["start_frame"]/self.frame_rate
            end = c["end_frame"]/self.frame_rate
            reason = c["reason"].removeprefix("cut_").replace("_", " ").capitalize()
            if active and c.get("manual_override") is True:
                title = "Manual cut"
            elif active and not ai and self.clock.silence_speed:
                title = f"Silence at {self.clock.silence_speed:g}×"
            elif active:
                title = f"{reason} removed"
            elif restored:
                title = "Restored" if ai else "Silence restored"
            else:
                title = "Needs review" if review else "Kept"
            title += f"   ·   {end-start:.1f}s"
            text = self.lines[key][0] if ai else ""
            append(key, 0, start, end, text, title, active=active, silence=not ai,
                   restored=restored, review=review)

        rows.sort(key=lambda r: r["start"])
        if mode in (0, 6) and not query:  # Everything and All decisions retain speech boundaries.
            rows = list(merge_silence_rows(rows, self.clock.silence_speed))
        self.shown_starts = [r["start"] for r in rows]
        self.rows.replace(rows)
        self.empty.setVisible(not rows)
        self.list.setVisible(bool(rows))
        if rows:
            i = next((i for i, r in enumerate(rows) if old and r["uid"] == old["uid"]), None)
            if i is None and old:
                i = next((i for i, r in enumerate(rows) if r["id"] == old["id"]), None)
            if i is None:
                i = max(0, min(len(rows)-1, old_index)) if mode or query else max(
                    0, bisect_right(self.shown_starts, self.source_position())-1)
            self.list.setCurrentIndex(self.rows.index(i, 0))
        self.highlight(self.source_position(), force=True)
        self.actions()

    def needs_review(self, cut):
        return bool(cut and is_semantic(cut) and cut.get("review") and cut["manual_override"] is None
                    and cut["probability"] >= self.session.settings["threshold"])

    def actions(self, *_):
        row = self.selected()
        c = self.session.cuts.get(row["id"]) if row else None
        here = self.audition and row and self.audition.ids == row["ids"]
        for b, original, caption in [(self.preview_btn, True, "Play original"), (self.edit_btn, False, "Play edit")]:
            stopping = here and self.original == original
            b.setEnabled(bool(row))
            b.setText("Stop" if stopping else caption)
            b.setIcon(icon("close" if stopping else "play"))
        self.restore_btn.setEnabled(bool(c and (not is_semantic(c) or self.session.settings["enabled"])))
        self.restore_btn.setText("Restore" if c and c["enabled"] else
                                 "Cut sentence" if c and is_semantic(c) else
                                 "Speed up" if self.clock.silence_speed else "Cut silence")
        self.restore_btn.setVisible(bool(c))
        self.restore_btn.setIcon(icon("undo" if c and c["enabled"] else "cut"))
        self.auto_btn.setVisible(bool(c and is_semantic(c) and c["manual_override"] is not None))
        if not row:
            self.info.setText("")
            self.edited_range.clear()
            self.original_range.clear()
            return
        self.edited_range.setText(time_range(row["edited_start"], row["edited_end"]))
        self.original_range.setText(time_range(row["start"], row["end"]))
        detail = row["id"] if len(row["ids"]) == 1 else row["label"]
        if c and is_semantic(c):
            detail += f"   ·   {c['probability']:.1%}"
            if row["review"]:
                detail += f"\nCheck {c['review']}."
        if self.audition:
            version = "original" if self.original else "edited"
            detail = f"Playing {version} excerpt   ·   Esc to return"
        self.info.setText(detail)
        tooltip = self.lines[row["id"]][0] if c and is_semantic(c) else row["label"]
        self.info.setToolTip(", ".join(row["ids"]) if len(row["ids"]) > 1 else tooltip)

    def clicked_row(self, index):
        self.setFocus()
        row = self.rows.rows[index.row()]
        if not row["active"]:
            self.load(row["start"], self.original, self.running)

    def double_clicked_row(self, index):
        if self.rows.rows[index.row()]["active"]:
            self.preview_selected()

    def total(self):
        return self.clock.original if self.original else self.clock.duration

    def source_position(self):
        return self.position if self.original else self.clock.source_time(self.position)

    def set_running(self, on):
        self.running = on
        self.boost_window = None
        self.update_speed()
        self.mpv.pause = not on
        self.play_btn.setIcon(icon("pause" if on else "play", "#10322d"))

    def load(self, source, original, playing, audition=None):
        """Rebuild only the in-memory EDL. mpv handles each splice internally."""
        self.original = original
        self.mode.button(int(original)).setChecked(True)
        self.audition = audition
        self.study_btn.setText("Back to slides" if audition and audition.key == "study" else "Study slides")
        self.explanations.listen.setText("Stop" if audition and audition.key == "explanation" else "Play passage")
        self.last_jump = None
        self.at_end = False
        self.sync_restore()
        self.actions()
        self.sync_ruler()
        t = source if original else self.clock.edited_time(source)
        self.position = max(0., min(t, self.total() - .05))
        self._loading = time.monotonic()
        media = str(self.session.source) if original or self.transcript_only else self.clock.edl(self.session.source)
        self.mpv.pause = True
        start = self.position if original else self.clock.media_time(self.position)
        self.mpv.loadfile(media, start=f"{start:.6f}")
        self.caption = None
        self.set_running(playing)
        self.refresh_position()

    def switch(self, index):
        self.load(self.source_position(), bool(index), self.running)

    def play(self):
        self.setFocus()
        if self.at_end:
            self.seek(0)
        self.set_running(not self.running)
        if self.running and self.position < .04 and not self.original:
            self.last_jump = self.clock.crossed(-1, 0)
            self.sync_restore()

    def step(self, delta):
        self.seek(self.position + delta)

    def seek(self, pos):
        self.setFocus()
        self.audition = None
        self.study_btn.setText("Study slides")
        self.explanations.listen.setText("Play passage")
        self.actions()
        self.last_jump = None
        self.at_end = False
        self.sync_restore()
        if self._loading is not None:
            # A seek sent to the outgoing file during a switch would be lost.
            self.load(pos if self.original else self.clock.source_time(pos), self.original, self.running)
            return
        self.position = min(max(0, pos), max(0, self.total() - .05))
        self._loading = time.monotonic()
        target = self.position if self.original else self.clock.media_time(self.position)
        self.mpv.seek(target, "absolute", "exact")
        self.boost_window = None
        self.update_speed()
        self.refresh_position()

    def preview_selected(self, original=True):
        self.setFocus()
        row = self.selected()
        if not row:
            return
        prior = self.audition
        if prior and prior.ids == row["ids"] and self.original == original:
            self.finish_preview()
            return
        start, end = row["start"], row["end"]
        if not original:
            start, end = self.clock.edited_time(start), self.clock.edited_time(end)
        # A/B switching must always return to the same point in the lecture.
        trial = Audition(row["id"], row["ids"], end + 1.1,
                         prior.return_source if prior else self.source_position(),
                         prior.return_original if prior else self.original,
                         prior.return_running if prior else self.running)
        lead = max(0., start - 1.1)
        self.load(lead if original else self.clock.source_time(lead), original, True, trial)

    def finish_preview(self):
        trial = self.audition
        self.load(trial.return_source, trial.return_original, trial.return_running)
        if trial.key == "study":
            if self.isFullScreen():
                self.fullscreen()
            self.show_study(True)

    def sync_restore(self):
        self.recover.setEnabled(self.last_jump is not None)
        if self.last_jump:
            secs = self.last_jump.end - self.last_jump.start
            self.recover.setText(f"Restore {secs:.1f}s   R")
            self.recover.setToolTip(f"Restore and replay {', '.join(self.last_jump.ids)}")
        else:
            self.recover.setText("Restore last skip   R")
            self.recover.setToolTip("Press R immediately after an automatic skip")

    def restore_last(self):
        if self.audition and not self.last_jump:
            key = self.audition.key
            cut = self.session.cuts.get(key)
            if cut and cut["enabled"]:
                self.change(self.audition.ids, False, replay=cut["start_frame"]/self.frame_rate)
        elif self.last_jump:
            self.change(self.last_jump.ids, False, replay=self.last_jump.start)

    def toggle_selected(self):
        row = self.selected()
        if row and row["id"] in self.session.cuts:
            cut = self.session.cuts[row["id"]]
            self.change(row["ids"], not cut["enabled"], replay=cut["start_frame"]/self.frame_rate)

    def auto_selected(self):
        row = self.selected()
        if row:
            self.change([row["id"]], None)

    def apply_silence(self):
        self.change(silence_speed=self.silence_speed.value() if self.silence_mode.currentIndex() else 0)

    def update_speed(self):
        base = float(self.speed.currentText()[:-1])
        rate, end = (1, None) if self.original else self.clock.playback_window(self.position)
        if rate > 1:
            # mpv's video clock can stall while queued audio changes speed.
            # Bound the boost by elapsed time too, and never restart it in
            # this pause after releasing it. Reserve a buffer and one tick.
            now = time.monotonic()
            remaining = (end - self.position) / base - .056
            if self.boost_window != (end, base):
                self.boost_window = (end, base)
                self.boost_deadline = now + remaining
            if remaining <= 0 or (self.running and now >= self.boost_deadline):
                rate = 1
                self.boost_deadline = min(now, self.boost_deadline)
        else:
            self.boost_window = None
        speed = base * rate
        if self.applied_speed != speed:
            self.mpv.speed = speed
            self.applied_speed = speed

    def change(self, ids=(), override=None, *, threshold=None, enabled=None, replay=None, silence_speed=None):
        self.throttle.stop()
        source = self.source_position()
        before = self.clock.keeps
        try:
            if not self.session.change(ids, override, threshold=threshold, enabled=enabled,
                                       silence_speed=silence_speed):
                return
        except ValueError as exc:
            self.sync_edit()
            self.status.setText(str(exc))
            return
        self.sync_edit()
        if replay is not None:
            self.load(max(0., replay - .9), False, True)
        elif self.audition:
            self.finish_preview()
        elif not self.original and before != self.clock.keeps:
            self.load(source, False, self.running)

    def history(self, redo):
        self.throttle.stop()
        source = self.source_position()
        self.session.history(redo)
        self.sync_edit()
        if self.audition:
            self.finish_preview()
        else:
            self.load(source, self.original, self.running)

    def tick(self):
        if self._closed:
            return
        if self.running and self.boost_window and time.monotonic() >= self.boost_deadline:
            self.update_speed()
        now = self.mpv.time_pos
        if now is not None and not self.original:
            now = self.clock.from_media(now)
        if self._loading is not None:
            elapsed = time.monotonic() - self._loading
            if now is None or self.mpv.seeking or abs(now-self.position) > max(.2, elapsed*2.5):
                if elapsed < 6:
                    return
                self._loading = None
                self.set_running(False)
                self.status.setText("Playback failed. Reopen the timeline.")
                return
            self._loading = None
            self.caption = None
        if now is None:
            return
        ended = self.mpv.eof_reached
        if self.audition and (now >= self.audition.stop or ended):
            self.finish_preview()
            return
        pos = self.total() if ended else now
        if self.running and not self.original and pos > self.position:
            jump = self.clock.crossed(self.position, pos)
            if jump:
                self.last_jump = jump
                self.sync_restore()
        if ended and not self.at_end:
            self.at_end = True
            self.set_running(False)
        if abs(self.position-pos) > .0001 or self.caption is None:
            self.position = pos
            self.update_speed()
            self.refresh_position()

    def refresh_position(self):
        self.time_label.setText(f"{stamp(self.position)} / {stamp(self.total())}")
        self.ruler.position(self.position)
        t = self.source_position()
        self.ruler.setAccessibleName(f"Seek. Original time {stamp(t)}")
        if not self.slides.isHidden():
            self.slides.sync(t)
        if not self.explanations.isHidden() and not (self.audition and self.audition.key == "explanation"):
            self.explanations.sync(t)
        self.highlight(t)
        self.captions()

    def highlight(self, t, force=False):
        i = bisect_right(self.shown_starts, t + 1e-8)-1
        row = self.rows.rows[i] if i >= 0 else None
        key = row["uid"] if row and t < row["end"] and (self.original or not row["active"]) else None
        if force or self.rows.current != key:
            self.rows.current = key
            self.list.viewport().update()
            if (key and not self.filter.currentIndex() and not self.search.text()
                    and not self.list.underMouse() and not self.audition):
                self.list.scrollTo(self.rows.index(i, 0), QAbstractItemView.PositionAtCenter)

    def captions(self):
        t = self.source_position()
        i = bisect_right(self.sub_starts, t)-1
        text = ""
        if self.cc.isChecked() and i >= 0:
            _, end, key, words = self.subs[i]
            if t < end and (self.original or key not in self.hidden):
                text = words
        if text != self.caption:
            self.caption = text
            if self.audio_only:
                self.audio_caption.setText(text or "Audio recording")
            else:
                self.mpv.show_text(text, 3600000)

    def toggle_mute(self):
        self.mpv.mute = not self.mpv.mute
        self.sound.setIcon(icon("mute" if self.mpv.mute or not self.volume.value() else "volume"))

    def set_volume(self, value):
        self.mpv.volume = value
        self.mpv.mute = False
        self.sound.setIcon(icon("volume" if value else "mute"))

    def fullscreen(self):
        full = not self.isFullScreen()
        for w in (self.header, self.inspector):
            w.setVisible(not full)
        self.compare.setVisible(not full and not self.transcript_only)
        self.panel.setVisible(not full and not self.transcript_only and not self.transcript_view.isHidden())
        self.slides.footer.setVisible(not full and not self.slides.isHidden())
        self.explanations.footer.setVisible(not full and not self.explanations.isHidden() and self.explanations.ready)
        if full:
            self.showFullScreen()
        else:
            self.showNormal()

    def escape(self):
        if self.audition:
            self.finish_preview()
        elif self.isFullScreen():
            self.fullscreen()
        else:
            self.search.clearFocus()
            self.number.clearFocus()

    def export_video(self):
        if self.slides_only:
            return
        if self.transcript_only:
            self.show_text()
            return
        if self.export_job:
            return
        self.apply_threshold()
        suggested = self.session.path.parent / f"{self.session.source.stem} - edited.mp4"
        dialog = ExportDialog(self, suggested, output_options(self.session.data))
        try:
            if not dialog.exec():
                return
            target = dialog.target()
            encoding = dialog.advanced.values()
        finally:
            dialog.deleteLater()
        outputs = export_paths(target)
        if any(out.resolve() in (self.session.source, self.session.path) or out.is_dir() for out in outputs):
            QMessageBox.warning(self, "Choose another name", "This would replace an input file or folder.")
            return
        existing = [out.name for out in outputs if out.exists()]
        if existing and QMessageBox.question(
                self, "Replace existing files?", "Replace these files after export?\n\n" + "\n".join(existing),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        job = self.export_job = ExportJob(self.session, target, encoding)
        job.progress.connect(self.export_progress)
        job.finished.connect(self.export_finished)
        self.export_btn.setEnabled(False)
        self.new_btn.setEnabled(False)
        self.folder_btn.hide()
        self.dismiss_btn.hide()
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.show()
        self.progress.show()
        self.percent.show()
        self.export_strip.show()
        self.export_strip.setToolTip("\n".join(map(str, outputs)))
        self.export_progress(0, "Starting export")
        job.start()

    def export_progress(self, value, stage):
        if self.export_job and not self.export_job.isInterruptionRequested():
            self.progress.setValue(value)
            self.percent.setText(f"{value}%")
            self.export_label.setText(stage)
            if value >= 99:
                self.cancel_btn.setEnabled(False)

    def cancel_export(self):
        if self.export_job:
            self.export_job.requestInterruption()
            self.cancel_btn.setEnabled(False)
            self.export_label.setText("Cancelling export…")

    def export_finished(self):
        job, self.export_job = self.export_job, None
        job.deleteLater()
        self.export_btn.setEnabled(True)
        self.new_btn.setEnabled(True)
        self.cancel_btn.hide()
        self.dismiss_btn.show()
        if job.error or job.cancelled:
            self.progress.hide()
            self.percent.hide()
            self.export_label.setText("Export failed" if job.error else "Export cancelled")
            if job.error:
                QMessageBox.warning(self, "Could not export", job.error)
        else:
            self.show_results(job.target.parent, f"Exported MP4, SRT and VTT   ·   {job.target.stem}")
        if self.close_after_export:
            self.close_after_export = False
            self.close()

    def show_results(self, folder, message=None):
        if not message and self.transcript_only:
            message = "Transcript ready   ·   TXT, SRT and VTT"
        if not message:
            files = "MP4, SRT and VTT" if (folder / "edited.mp4").exists() else "SRT and VTT"
            message = f"Project ready   ·   Timeline, {files}"
        self.progress.setValue(100)
        self.percent.setText("100%")
        self.export_label.setText(message)
        self.export_dir = folder
        self.export_strip.setToolTip(str(folder))
        self.cancel_btn.hide()
        for w in (self.progress, self.percent, self.folder_btn, self.dismiss_btn, self.export_strip):
            w.show()

    def show_export_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.export_dir)))

    def save(self):
        self.apply_threshold()
        if not self.session.dirty:
            return True
        try:
            self.session.save()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Could not save timeline", str(exc))
            return False
        self.sync_edit()
        return True

    def confirm_changes(self):
        if self.matching:
            QMessageBox.information(self, "Matching in progress", "Finish or cancel matching before switching projects.")
            return False
        self.apply_threshold()
        if not self.session.dirty:
            return True
        choice = QMessageBox.question(self, "Unsaved edits", "Save changes to this timeline?",
                                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        return choice == QMessageBox.Discard or (choice == QMessageBox.Save and self.save())

    def project_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.session.path.parent)))

    def full_text(self):
        data = self.session.data
        return transcript_text(data["words"], data.get("output", {}).get("include_speakers", False))

    def copy_text(self):
        QApplication.clipboard().setText(self.full_text())
        self.status.setText("Transcript copied")

    def show_text(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Full transcript · Lecture Cut")
        dialog.setStyleSheet(STYLE + "QDialog {background:#101318;} QPlainTextEdit {background:#191e26; padding:14px; font-size:15px;}")
        dialog.resize(740, 590)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("Original transcript · Includes all spoken words", "title"))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(self.full_text())
        layout.addWidget(text)
        actions = QHBoxLayout()
        actions.addWidget(button("Open folder", self.project_folder, "open"))
        actions.addStretch()
        actions.addWidget(button("Close", dialog.accept))
        copy = button("Copy full transcript", self.copy_text, "copy", style="primary", color="#10322d")
        copy.clicked.connect(lambda: copy.setText("Copied"))
        actions.addWidget(copy)
        layout.addLayout(actions)
        dialog.exec()
        dialog.deleteLater()

    def transcribe_slides(self):
        if self.matching or self.export_job or not self.slides_only:
            return
        if not self.explanations.can_transcribe:
            QMessageBox.information(self, "No audio", "This video has no audio track. Link a timed transcript instead.")
            return
        self.set_running(False)
        source = self.source_position()
        dialog = NewVideoDialog(self, transcript_only=True, slide_session=self.session)
        if dialog.exec() and self.open_project(dialog.timeline, source=source):
            self.select_section(2)
            if self.explanations.match.isEnabled() and not self.explanations.ready:
                self.explanations.run()
        dialog.deleteLater()

    def create_edit(self):
        if self.export_job or not self.transcript_only or self.matching or self.slides_only:
            return
        self.set_running(False)
        source = self.audition.return_source if self.audition else self.source_position()
        dialog = NewVideoDialog(self, upgrade=self.session)
        if dialog.exec() and self.open_project(dialog.timeline, source=source):
            self.show_results(dialog.timeline.parent)
        dialog.deleteLater()

    def new_video(self):
        if self.export_job:
            return
        self.set_running(False)
        if not self.confirm_changes():
            return
        dialog = ProjectDialog(self)
        if dialog.exec() and self.open_project(dialog.timeline):
            if dialog.transcribe_slides:
                self.transcribe_slides()
            elif self.explanations.ready and not self.explanations.track.stale:
                self.open_study()
            elif dialog.processed:
                self.show_results(dialog.timeline.parent)
        dialog.deleteLater()

    def open_file(self):
        self.set_running(False)
        path, _ = QFileDialog.getOpenFileName(self, "Open project or timeline", str(self.session.path.parent),
                                              "Projects and timelines (*.json)")
        if not path or not self.confirm_changes():
            return
        if self.open_project(Path(path)) and self.explanations.ready and not self.explanations.track.stale:
            self.open_study()

    def open_project(self, path, *, source=None):
        if self.matching:
            return False
        try:
            session = ReviewSession(path)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            QMessageBox.warning(self, "Could not open timeline", str(exc))
            return
        self.remember_position()
        self.session = session
        if not self.export_job:
            self.export_strip.hide()
        self.start_session(source)
        return True

    def closeEvent(self, event):
        self.set_running(False)
        if self.matching:
            event.ignore()
            if QMessageBox.question(self, "Matching in progress", "Cancel matching and close the player?",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                if self.matching:
                    self.matching.finished.connect(self.close)
                    (self.slides if self.slides.job else self.explanations).cancel()
                else:
                    QTimer.singleShot(0, self.close)
            return
        if self.export_job:
            answer = QMessageBox.question(self, "Export in progress", "Cancel the export and close the player?",
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            if self.export_job:
                event.ignore()
                self.close_after_export = True
                self.cancel_export()
                return
        if not self.confirm_changes():
            event.ignore()
            return
        self.remember_position()
        self.timer.stop()
        self._closed = True
        self.page_cache.reset()
        self.page_cache.pool.waitForDone()
        self.mpv.terminate()
        event.accept()


def main(path: Path | None = None) -> int:
    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setApplicationName("Lecture Cut")
    preferences = QSettings("LectureCut", "LectureCut")
    processed = False
    transcribe_slides = False
    automatic = path is None
    if path is None:
        last = preferences.value("lastTimeline", "", type=str)
        candidate = Path(last) if last else APP_ROOT / "lecture_edit" / "timeline.json"
        if candidate.is_file():
            path = candidate
    while True:
        if path is None or path.suffix.casefold() != ".json":
            automatic = False
            dialog = ProjectDialog(video=path)
            if not dialog.exec():
                return 0
            path = dialog.timeline
            processed = dialog.processed
            transcribe_slides = dialog.transcribe_slides
        try:
            player = Player(path, preferences=preferences)
            break
        except (OSError, ImportError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            if automatic and not isinstance(exc, (ImportError, RuntimeError)):
                QMessageBox.warning(None, "Could not reopen timeline", f"{path}\n{exc}")
                path = None
                continue
            QMessageBox.critical(None, "Could not open Lecture Cut", str(exc))
            return 1
    player.show()
    if transcribe_slides:
        QTimer.singleShot(0, player.transcribe_slides)
    if processed:
        player.show_results(path.parent)
    return app.exec()


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timeline", type=Path, nargs="?")
    raise SystemExit(main(parser.parse_args().timeline))

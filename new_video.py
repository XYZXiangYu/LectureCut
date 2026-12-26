"""Desktop setup and progress for a new lecture project."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from gemini_keys import desktop_keys, safe_error
from key_dialog import manage_key
from pipeline import VideoSettings, process_video, suggested_folder
from player_widgets import MINT, STYLE, button, icon, stamp

VIDEO_FILTER = "Videos (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts *.wmv *.mxf);;All files (*)"
JSON_FILTER = "JSON files (*.json)"


class PipelineJob(QThread):
    progress = Signal(int, str)

    def __init__(self, settings, *, api_key=None):
        super().__init__()
        self.settings = settings
        self._api_key = api_key
        self.result = None
        self.error = None
        self.last = None

    def report(self, percent, message):
        if percent < 100 and self.isInterruptionRequested():
            raise InterruptedError()
        if (percent, message) != self.last:
            self.last = percent, message
            self.progress.emit(percent, message)

    def run(self):
        try:
            self.result = process_video(self.settings, self.report, api_key=self._api_key)
        except InterruptedError:
            pass
        except Exception as exc:
            self.error = safe_error(exc, self._api_key)
        finally:
            self._api_key = None


def number(value, low, high, step=1, suffix="", digits=0):
    field = QDoubleSpinBox() if digits else QSpinBox()
    if digits:
        field.setDecimals(digits)
    field.setRange(low, high)
    field.setSingleStep(step)
    field.setValue(value)
    field.setSuffix(suffix)
    field.setButtonSymbols(QSpinBox.NoButtons)
    field.setAlignment(Qt.AlignCenter)
    field.setMinimumWidth(84)
    return field


def silence_controls():
    mode = combo("Remove", "Speed up")
    speed = number(4, 1, 32, .5, "×", 2)
    speed.setKeyboardTracking(False)
    speed.hide()
    mode.currentIndexChanged.connect(lambda index: speed.setVisible(index == 1))
    return mode, speed


def combo(*items):
    field = QComboBox()
    field.addItems(items)
    return field


def horizontal(*items):
    container = QWidget()
    row = QHBoxLayout(container)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(10)
    for item in items:
        if isinstance(item, str):
            row.addWidget(QLabel(item))
        else:
            row.addWidget(item, 0 if hasattr(item, "clicked") else 1)
    return container


def hint(text=""):
    note = QLabel(text, objectName="sub")
    note.setWordWrap(True)
    note.setTextFormat(Qt.PlainText)
    return note


class NewVideoDialog(QDialog):
    def __init__(self, parent=None, video=None):
        super().__init__(parent)
        self.setWindowTitle("New video · Lecture Cut")
        self.setWindowIcon(icon("logo", MINT))
        self.setStyleSheet(STYLE + """
            QDialog { background:#101318; }
            QSpinBox { background:#12171f; border:1px solid #343d4b; padding:6px; border-radius:7px; }
            QSpinBox:focus {border-color:#5ee4c5;}
            QTabWidget::pane {background:#191e26; border:1px solid #2b333e; border-radius:8px;}
            QTabBar::tab {background:#171b22; color:#adb7c9; padding:9px 16px; }
            QTabBar::tab:selected {background:#284b48; color:#8defd7;}
            QTabBar::tab:hover {color:#5ee4c5;}
            QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {color:#748196;}
        """)
        self.setMinimumWidth(610)
        self.job = None
        self.timeline = None
        self.processed = False
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self.elapsed)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(13)
        top = QHBoxLayout()
        top.addWidget(QLabel("New video", objectName="brand"))
        top.addStretch()
        self.key_btn = button("Gemini API key", self.configure_key, "key")
        top.addWidget(self.key_btn)
        self.open_btn = button("Open timeline", self.open_existing, "open")
        top.addWidget(self.open_btn)
        outer.addLayout(top)
        self.config = QWidget()
        form = QVBoxLayout(self.config)
        form.setSpacing(13)
        form.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.config)

        files = QFormLayout()
        files.setSpacing(10)
        self.video = QLineEdit(placeholderText="Select a video recording")
        self.folder = QLineEdit(placeholderText="New or empty project folder")
        self.video.editingFinished.connect(self.suggest)
        files.addRow("Video", horizontal(self.video, button("Browse", self.pick_video)))
        files.addRow("Project folder", horizontal(self.folder, button("Browse", self.pick_folder)))
        form.addLayout(files)
        self.tabs = QTabWidget()
        form.addWidget(self.tabs)

        self.audio_form = self.page("Transcript")
        self.transcript = combo("Gemini Transcribe 1", "Use saved transcript")
        self.audio_form.addRow("Transcription", self.transcript)
        self.raw = QLineEdit(placeholderText="Matching raw.json with word timestamps")
        self.raw_picker = horizontal(self.raw, button("Browse", lambda: self.pick_json(self.raw)))
        self.audio_form.addRow("Transcript file", self.raw_picker)
        self.language = QLineEdit(placeholderText="Auto-detect or enter en-US")
        self.chunk = number(45, 1, 45, suffix=" min")
        self.audio_options = horizontal(self.language, "Chunk length", self.chunk)
        self.audio_form.addRow("Language", self.audio_options)
        self.speakers = QCheckBox("Detect speakers using chunks of up to 15 minutes")
        self.audio_form.addRow("", self.speakers)
        self.offset = number(0, -600000, 600000, 10, " ms")
        self.audio_form.addRow("Time correction", horizontal(self.offset, hint("Use 0 for audio extracted from this video.")))

        cuts = self.cut_form = self.page("Cuts")
        self.silence_mode, self.silence_speed = silence_controls()
        cuts.addRow("Silences", horizontal(self.silence_mode, self.silence_speed))
        self.silence = number(1.2, .05, 300, .1, " s", 2)
        self.padding = number(.18, 0, 10, .01, " s", 2)
        self.vad = number(.45, .01, .99, .01, digits=2)
        cuts.addRow("Minimum silence", horizontal(self.silence, "Padding", self.padding, "Silero VAD", self.vad))
        self.semantic = combo("Gemini Decision 2", "Use saved scores", "Silence only")
        self.semantic.setToolTip("Use transcript scores to skip filler, retakes, troubleshooting, chatter and tangents.")
        self.threshold = number(.95, 0, 1, .01, digits=3)
        cuts.addRow("AI speech cuts", horizontal(self.semantic, "Confidence", self.threshold))
        self.scores = QLineEdit(placeholderText="Matching decisions.json")
        self.score_picker = horizontal(self.scores, button("Browse", lambda: self.pick_json(self.scores)))
        cuts.addRow("Score file", self.score_picker)
        cuts.addRow(hint("Higher confidence keeps more speech. You can restore cuts or change the confidence in the player."))

        output = self.page("Output")
        self.characters = number(42, 12, 120)
        self.lines = number(2, 1, 5)
        output.addRow("Subtitles", horizontal("Characters per line", self.characters, "Lines", self.lines))
        self.preset = combo("veryfast", "ultrafast", "faster", "fast", "medium", "slow")
        self.crf = number(19, 0, 51)
        self.encoder = horizontal(self.preset, "Quality (CRF)", self.crf)
        output.addRow("H.264 preset", self.encoder)
        output.addRow(hint("Lower CRF improves quality and increases file size. The project keeps the transcript, timeline, caches and synchronized SRT and VTT files together."))

        self.render = QCheckBox("Render edited.mp4 with synchronized SRT and VTT")
        self.render.setChecked(True)
        form.addWidget(self.render)
        self.notice = hint()
        form.addWidget(self.notice)
        self.confirm_cloud = QCheckBox("I meet the Gemini terms and have permission to send this material.")
        form.addWidget(self.confirm_cloud)
        self.status = QWidget()
        status = QVBoxLayout(self.status)
        status.setContentsMargins(0, 0, 0, 0)
        heading = QHBoxLayout()
        self.stage = QLabel(objectName="title")
        self.stage.setTextFormat(Qt.PlainText)
        self.stage.setWordWrap(True)
        self.elapsed_label = QLabel(objectName="stamp")
        heading.addWidget(self.stage, 1)
        heading.addWidget(self.elapsed_label)
        status.addLayout(heading)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        status.addWidget(self.bar)
        outer.addWidget(self.status)
        self.status.hide()

        bottom = QHBoxLayout()
        bottom.addStretch()
        self.cancel = button("Cancel", self.reject)
        self.start = button("Start processing", self.run, "play", style="primary", color="#10322d")
        bottom.addWidget(self.cancel)
        bottom.addWidget(self.start)
        outer.addLayout(bottom)
        # A fresh installation can be used without a key or any upload.
        self.transcript.setCurrentIndex(1)
        self.semantic.setCurrentIndex(2)
        # A change in the material to be sent needs a fresh review of the notice.
        for field in (self.video, self.raw):
            field.textChanged.connect(lambda: self.confirm_cloud.setChecked(False))
        for field in (self.transcript, self.semantic):
            field.currentIndexChanged.connect(lambda: self.confirm_cloud.setChecked(False))
        self.transcript.currentIndexChanged.connect(self.refresh)
        self.semantic.currentIndexChanged.connect(self.refresh)
        self.speakers.toggled.connect(self.refresh)
        self.render.toggled.connect(self.refresh)
        self.refresh()
        if video:
            self.set_video(video)
        self.resize(655, self.sizeHint().height())

    def page(self, name):
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(16, 16, 16, 16)
        form.setSpacing(11)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.tabs.addTab(page, name)
        return form

    def refresh(self):
        online = self.transcript.currentIndex() == 0
        scoring = self.semantic.currentIndex()
        self.audio_form.setRowVisible(self.raw_picker, not online)
        self.audio_form.setRowVisible(self.audio_options, online)
        self.audio_form.setRowVisible(self.speakers, online)
        self.chunk.setMaximum(15 if self.speakers.isChecked() else 45)
        self.threshold.setEnabled(scoring != 2)
        self.cut_form.setRowVisible(self.score_picker, scoring == 1)
        self.encoder.setEnabled(self.render.isChecked())
        sent = []
        if online:
            sent.append("extracted audio")
        if scoring == 0:
            sent.append("transcript text")
        self.confirm_cloud.setVisible(bool(sent))
        if sent:
            try:
                source = desktop_keys.current()[1]
            except RuntimeError:
                source = "Use a session key"
            self.notice.setText(f"Gemini receives {' and '.join(sent)}. API quota applies.   ·   {source}\n"
                                "18+ professional or business use only. EEA, UK and Swiss distribution requires "
                                "paid service. See Gemini API key → Privacy & terms.")
        else:
            self.notice.setText("Offline processing. No data will be sent to Gemini.")
            self.confirm_cloud.setChecked(False)

    def configure_key(self):
        accepted = manage_key(self)
        self.refresh()
        return accepted

    def suggest(self):
        if self.video.text().strip() and not self.folder.text().strip():
            self.folder.setText(str(suggested_folder(Path(self.video.text()).resolve())))

    def set_video(self, video):
        self.video.setText(str(Path(video).resolve()))
        self.folder.clear()
        self.suggest()

    def pick_video(self):
        file, _ = QFileDialog.getOpenFileName(self, "Select a recording", self.video.text(), VIDEO_FILTER)
        if file:
            self.set_video(file)

    def pick_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Choose an empty project folder",
                                                str(Path(self.folder.text()).parent))
        if path:
            self.folder.setText(path)

    def pick_json(self, field):
        path, _ = QFileDialog.getOpenFileName(self, "Select a saved file", field.text(), JSON_FILTER)
        if path:
            field.setText(path)

    def open_existing(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open a timeline", self.folder.text(), JSON_FILTER)
        if path:
            self.timeline = Path(path)
            self.accept()

    def settings(self):
        self.suggest()

        def required(field, name):
            value = field.text().strip().strip('"')
            if not value:
                raise ValueError(f"Select {name}.")
            return Path(value).expanduser().resolve()

        saved = self.transcript.currentIndex() == 1
        return VideoSettings(
            video=required(self.video, "a video"), folder=required(self.folder, "a project folder"),
            raw=required(self.raw, "a saved transcript") if saved else None,
            language=self.language.text().strip() if not saved else "",
            chunk_minutes=self.chunk.value(), diarize=not saved and self.speakers.isChecked(),
            min_silence=self.silence.value(), padding=self.padding.value(), vad_threshold=self.vad.value(),
            silence_speed=self.silence_speed.value() if self.silence_mode.currentIndex() else 0,
            offset_ms=self.offset.value(), semantic=self.semantic.currentIndex() != 2,
            scores=required(self.scores, "saved scores") if self.semantic.currentIndex() == 1 else None,
            threshold=self.threshold.value(), render=self.render.isChecked(), preset=self.preset.currentText(),
            crf=self.crf.value(), max_chars=self.characters.value(), max_lines=self.lines.value())

    def run(self):
        if self.job:
            return
        try:
            settings = self.settings()
            settings.validate()
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Check processing settings", str(exc))
            return
        key = None
        if not settings.raw or (settings.semantic and not settings.scores):
            if not self.confirm_cloud.isChecked():
                QMessageBox.information(self, "Check cloud access",
                                        "Review Privacy & terms under Gemini API key and confirm eligibility "
                                        "and permission before uploading.")
                return
            try:
                key = desktop_keys.current()[0]
            except RuntimeError:
                pass
            if not key:
                if not self.configure_key():
                    return
                try:
                    key = desktop_keys.current()[0]
                except RuntimeError as exc:
                    QMessageBox.warning(self, "Cannot read key", str(exc))
                    return
                if not key:
                    return
        self.config.setEnabled(False)
        self.key_btn.setEnabled(False)
        self.open_btn.setEnabled(False)
        self.start.hide()
        self.cancel.setText("Cancel processing")
        self.status.show()
        self.started = time.monotonic()
        self.update_status(0, "Starting…")
        self.timer.start()
        self.job = PipelineJob(settings, api_key=key)
        self.job.progress.connect(self.update_status)
        self.job.finished.connect(self.finished_job)
        self.job.start()

    def elapsed(self):
        self.elapsed_label.setText(f"{self.bar.value()}%   ·   {stamp(time.monotonic()-self.started)}")

    def update_status(self, percent, text):
        if self.job and self.job.isInterruptionRequested():
            return
        self.stage.setText(text)
        self.bar.setValue(percent)
        self.elapsed()

    def finished_job(self):
        job, self.job = self.job, None
        self.timer.stop()
        job.deleteLater()
        if job.result:
            self.timeline = job.result
            self.processed = True
            self.accept()
            return
        self.config.setEnabled(True)
        self.key_btn.setEnabled(True)
        self.open_btn.setEnabled(True)
        self.cancel.setEnabled(True)
        self.cancel.setText("Close")
        self.start.setText("Retry processing")
        self.start.show()
        self.stage.setText("Processing failed" if job.error else "Processing cancelled")
        if job.error:
            QMessageBox.warning(self, "Could not finish processing", job.error)

    def reject(self):
        if self.job:
            self.job.requestInterruption()
            self.cancel.setEnabled(False)
            self.stage.setText("Cancelling after the current operation…")
        else:
            super().reject()

    def closeEvent(self, event):
        if self.job:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

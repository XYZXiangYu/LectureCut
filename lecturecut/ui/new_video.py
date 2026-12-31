"""Desktop setup and progress for a new lecture project."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QSpinBox, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from lecturecut.gemini.gemini_keys import desktop_keys, safe_error
from lecturecut.ui.key_dialog import manage_key
from lecturecut.pipeline import VideoSettings, process_video, suggested_folder
from lecturecut.ui.player_widgets import MINT, STYLE, button, icon, move_video_option, stamp

VIDEO_FILTER = "Videos (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts *.wmv *.mxf);;All files (*)"
MEDIA_FILTER = "Recordings (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts *.wmv *.mxf *.mp3 *.wav *.flac *.m4a *.aac *.ogg *.opus);;All files (*)"
JSON_FILTER = "JSON files (*.json)"


class PipelineJob(QThread):
    progress = Signal(int, str)

    def __init__(self, settings, *, api_key=None):
        super().__init__()
        self.settings = settings
        self._api_key = api_key
        self.result = None
        self.error = None
        self.warning = None
        self.last = None

    def report(self, percent, message):
        if percent < 100 and self.isInterruptionRequested():
            raise InterruptedError()
        if (percent, message) != self.last:
            self.last = percent, message
            self.progress.emit(percent, message)

    def run(self):
        try:
            self.result = process_video(self.settings, self.report, api_key=self._api_key,
                                        warning=self.record_warning)
        except InterruptedError:
            pass
        except Exception as exc:
            self.error = safe_error(exc, self._api_key)
        finally:
            self._api_key = None

    def record_warning(self, message):
        self.warning = message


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


class AdvancedExportSettings(QWidget):
    def __init__(self, preset="veryfast", crf=19, *, embed_subtitles=False, burn_subtitles=False):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.embed_subtitles = QCheckBox("Embed subtitles in MP4 (selectable track)")
        self.embed_subtitles.setChecked(embed_subtitles)
        self.embed_subtitles.setToolTip("Viewers can turn subtitles on or off. Separate SRT and VTT files are still saved.")
        layout.addWidget(self.embed_subtitles)
        self.burn_subtitles = QCheckBox("Burn subtitles into video (always visible)")
        self.burn_subtitles.setChecked(burn_subtitles)
        self.burn_subtitles.setToolTip("Draw captions permanently on the exported video. The original stays unchanged.")
        layout.addWidget(self.burn_subtitles)
        self.both_notice = hint("Both options create one MP4. Some players may show the captions twice.")
        layout.addWidget(self.both_notice)
        self.embed_subtitles.toggled.connect(self.update_notice)
        self.burn_subtitles.toggled.connect(self.update_notice)
        self.update_notice()
        self.toggle = QToolButton()
        self.toggle.setText("Advanced export settings")
        self.toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toggle.setCheckable(True)
        self.toggle.setCursor(Qt.PointingHandCursor)
        self.toggle.setStyleSheet("QToolButton {border:none; padding:4px; color:#bcd0df;} "
                                  "QToolButton:hover {color:#5ee4c5;}")
        layout.addWidget(self.toggle, 0, Qt.AlignLeft)
        self.options = QWidget(objectName="panel")
        controls = QVBoxLayout(self.options)
        controls.setContentsMargins(14, 12, 14, 12)
        self.preset = combo("ultrafast", "veryfast", "faster", "fast", "medium", "slow")
        if self.preset.findText(preset) < 0:
            self.preset.addItem(preset)
        self.preset.setCurrentText(preset)
        self.crf = number(crf, 0, 51)
        controls.addWidget(horizontal("H.264 preset", self.preset, "Quality (CRF)", self.crf))
        controls.addWidget(hint("Slower presets can reduce file size. Lower CRF improves quality and usually increases file size."))
        layout.addWidget(self.options)
        self.toggle.toggled.connect(self.expand)
        self.expand(False)

    def expand(self, expanded):
        self.toggle.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self.options.setVisible(expanded)

    def update_notice(self):
        self.both_notice.setVisible(self.embed_subtitles.isChecked() and self.burn_subtitles.isChecked())

    def values(self):
        return dict(preset=self.preset.currentText(), crf=self.crf.value(),
                    embed_subtitles=self.embed_subtitles.isChecked(), burn_subtitles=self.burn_subtitles.isChecked())


class ProjectDialog(QDialog):
    def __init__(self, parent=None, video=None):
        super().__init__(parent)
        self.video = video
        self.timeline = None
        self.processed = False
        self.transcribe_slides = False
        self.setWindowTitle("New project · Lecture Cut")
        self.setWindowIcon(icon("logo", MINT))
        self.setStyleSheet(STYLE + """
            QDialog {background:#101318;}
            QPushButton#workflow {background:#191e26; border-radius:12px;}
            QPushButton#workflow:hover, QPushButton#workflow:focus {border-color:#5ee4c5; background:#1d2b30;}
            QPushButton#workflow QLabel {background:transparent;}
        """)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 24, 26, 20)
        outer.setSpacing(18)
        outer.addWidget(QLabel("What would you like to do?", objectName="brand"))
        if video:
            outer.addWidget(hint(Path(video).name))
        cards = QHBoxLayout()
        cards.setSpacing(14)
        outer.addLayout(cards)
        for title, glyph, description, action, only in (
            ("Edit video", "cut", "Transcribe a video, shorten pauses and review optional AI speech cuts.",
             "Set up an edit  →", False),
            ("Transcribe", "captions", "Get copy-ready text and subtitles from audio or video. Create an edit later.",
             "Set up transcription  →", True),
            ("Match slides", "slides", "Sync one or more PDF decks with a video. Review and correct slide changes offline.",
             "Choose video and PDFs  →", None),
        ):
            card = QPushButton(objectName="workflow")
            card.setAccessibleName(title)
            card.setCursor(Qt.PointingHandCursor)
            card.setFixedSize(274, 202)
            layout = QVBoxLayout(card)
            layout.setContentsMargins(20, 18, 20, 18)
            layout.setSpacing(9)
            mark = QLabel()
            mark.setPixmap(icon(glyph, MINT).pixmap(32, 30))
            for widget in (mark, QLabel(title, objectName="brand"), hint(description),
                           QLabel(action, objectName="saved")):
                widget.setAttribute(Qt.WA_TransparentForMouseEvents)
                layout.addWidget(widget)
            card.clicked.connect(lambda checked=False, mode=only: self.configure(mode))
            cards.addWidget(card)
        bottom = QHBoxLayout()
        bottom.addWidget(button("Open existing project", self.open_existing, "open"))
        bottom.addWidget(button("Batch processing", self.batch, "copy",
                                "Queue multiple edits, transcriptions and slide matches"))
        bottom.addStretch()
        bottom.addWidget(button("Cancel", self.reject))
        outer.addLayout(bottom)

    def configure(self, only):
        if only is None:
            from lecturecut.ui.slide_setup import NewSlidesDialog
            dialog = NewSlidesDialog(self, self.video)
            if dialog.exec():
                self.timeline = dialog.project
                self.transcribe_slides = dialog.transcribe.isChecked()
                self.accept()
            dialog.deleteLater()
            return
        dialog = NewVideoDialog(self, self.video, transcript_only=only)
        if dialog.exec():
            self.timeline, self.processed = dialog.timeline, dialog.processed
            self.accept()
        dialog.deleteLater()

    def open_existing(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open project", "", JSON_FILTER)
        if path:
            self.timeline = Path(path)
            self.accept()

    def batch(self):
        from lecturecut.ui.batch_dialog import BatchDialog
        dialog = BatchDialog(self, self.video)
        if dialog.exec():
            self.timeline = dialog.timeline
            self.accept()
        dialog.deleteLater()


class NewVideoDialog(QDialog):
    def __init__(self, parent=None, video=None, *, transcript_only=False, upgrade=None, slide_session=None,
                 batch_videos=(), reserved=()):
        super().__init__(parent)
        self.batch_videos = batch_videos
        self.slide_session = slide_session
        self.transcript_only = transcript_only
        self.upgrade = upgrade
        title = "Create edit" if upgrade else "Transcribe" if transcript_only else "Edit video"
        self.setWindowTitle(f"{title} · Lecture Cut")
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
        top.addWidget(QLabel(title, objectName="brand"))
        top.addStretch()
        self.key_btn = button("Gemini API key", self.configure_key, "key")
        top.addWidget(self.key_btn)
        outer.addLayout(top)
        self.config = QWidget()
        form = QVBoxLayout(self.config)
        form.setSpacing(13)
        form.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.config)

        files = QFormLayout()
        files.setSpacing(10)
        self.video = QLineEdit(placeholderText="Select audio or video" if transcript_only else "Select a video recording")
        self.folder = QLineEdit(placeholderText="New or empty project folder")
        self.video.editingFinished.connect(self.suggest)
        self.video_picker = horizontal(self.video, button("Browse", self.pick_video))
        self.folder_picker = horizontal(self.folder, button("Browse", self.pick_folder))
        files.addRow("Recording" if transcript_only else "Video", self.video_picker)
        files.addRow("Project folder", self.folder_picker)
        self.move_video = move_video_option()
        if not slide_session and (not upgrade or upgrade.data["source"]["video_stream"] is None):
            files.addRow("", self.move_video)
        else:
            self.move_video.setChecked(False)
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
        self.audio_form.addRow("Time correction", horizontal(self.offset, hint("Use 0 for audio from this recording.")))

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
        output.addRow(hint("Saves the complete transcript as plain text, SRT and VTT subtitles, and reusable word timings."
                           if transcript_only else "SRT and VTT subtitles are saved with the timeline. You can export the video later with Ctrl+E."))

        self.render = QCheckBox("Render edited.mp4 now (optional)")
        self.render.setToolTip("SRT and VTT are always saved. You can export the video later with Ctrl+E.")
        form.addWidget(self.render)
        self.advanced = AdvancedExportSettings()
        form.addWidget(self.advanced)
        self.advanced.hide()
        self.render.toggled.connect(self.advanced.setVisible)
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
        if transcript_only:
            self.tabs.setTabVisible(1, False)
            self.render.hide()
            self.start.setText("Transcribe")
            self.transcript.setCurrentIndex(0)
            files.addRow(hint("Includes copy-ready TXT, SRT and VTT. You can create an edit later."))
        if upgrade:
            self.start.setText("Create edit")
            self.tabs.setTabVisible(0, False)
            self.tabs.setCurrentIndex(1)
            self.folder_picker.setEnabled(False)
            self.folder.setText(str(upgrade.path.parent))
            self.raw.setText(str(upgrade.path.parent / "raw.json"))
            self.offset.setValue(upgrade.data["settings"]["offset_ms"])
            self.characters.setValue(upgrade.data["output"]["max_chars_per_line"])
            self.lines.setValue(upgrade.data["output"]["max_lines"])
            files.addRow(hint("Using the saved transcript. No transcription request or audio upload."))
            if upgrade.data["source"]["video_stream"] is None:
                files.addRow(hint("Choose the matching video with the same start and duration as the audio."))
            else:
                self.video.setText(str(upgrade.source))
                self.video_picker.setEnabled(False)
        # A change in the material to be sent needs a fresh review of the notice.
        for field in (self.video, self.raw):
            field.textChanged.connect(lambda: self.confirm_cloud.setChecked(False))
        for field in (self.transcript, self.semantic):
            field.currentIndexChanged.connect(lambda: self.confirm_cloud.setChecked(False))
        self.transcript.currentIndexChanged.connect(self.refresh)
        self.semantic.currentIndexChanged.connect(self.refresh)
        self.speakers.toggled.connect(self.refresh)
        self.refresh()
        if video:
            self.set_video(video)
        if slide_session:
            self.video.setText(str(slide_session.source))
            self.folder.setText(str(slide_session.path.parent))
            self.video_picker.setEnabled(False)
            self.folder_picker.setEnabled(False)
            self.start.setText("Add transcript")
            files.addRow(hint("Keeps your video and slide corrections. Matched slides will be linked to the transcript automatically."))
        if batch_videos:
            self.set_video(batch_videos[0])
            self.folder.setText(str(suggested_folder(batch_videos[0], reserved)))
            self.video_picker.setEnabled(False)
            self.move_video.setChecked(False)
            files.setRowVisible(self.move_video, False)
            self.key_btn.hide()
            self.start.setText("Add to queue")
            if len(batch_videos) > 1:
                files.setRowVisible(self.video_picker, False)
                files.setRowVisible(self.folder_picker, False)
                files.addRow(hint(f"Apply these settings to {len(batch_videos)} recordings. Each gets a new "
                                  "project beside the original. For saved transcripts or scores, add one file at a time."))
                self.transcript.setCurrentIndex(0)
                for field in (self.transcript, self.semantic):
                    field.model().item(1).setEnabled(False)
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
        sent = []
        if online:
            sent.append("extracted audio")
        if scoring == 0:
            sent.append("transcript text")
        self.confirm_cloud.setVisible(bool(sent) and not self.batch_videos)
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
        if self.upgrade:
            return
        self.folder.clear()
        self.suggest()

    def pick_video(self):
        file, _ = QFileDialog.getOpenFileName(self, "Select a recording", self.video.text(),
                                               MEDIA_FILTER if self.transcript_only else VIDEO_FILTER)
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

    def settings(self):
        self.suggest()

        def required(field, name):
            value = field.text().strip().strip('"')
            if not value:
                raise ValueError(f"Select {name}.")
            return Path(value).expanduser().resolve()

        saved = self.transcript.currentIndex() == 1
        return VideoSettings(
            transcript_only=self.transcript_only, upgrade=bool(self.upgrade),
            slide_project_digest=self.slide_session.digest if self.slide_session else "",
            move_video=self.move_video.isChecked(),
            video=required(self.video, "a recording"), folder=required(self.folder, "a project folder"),
            raw=required(self.raw, "a saved transcript") if saved else None,
            language=self.language.text().strip() if not saved else "",
            chunk_minutes=self.chunk.value(), diarize=not saved and self.speakers.isChecked(),
            min_silence=self.silence.value(), padding=self.padding.value(), vad_threshold=self.vad.value(),
            silence_speed=self.silence_speed.value() if self.silence_mode.currentIndex() else 0,
            offset_ms=self.offset.value(), semantic=self.semantic.currentIndex() != 2,
            scores=required(self.scores, "saved scores") if self.semantic.currentIndex() == 1 else None,
            threshold=self.threshold.value(), render=self.render.isChecked(),
            max_chars=self.characters.value(), max_lines=self.lines.value(),
            **(self.advanced.values() if self.render.isChecked() else {}))

    def run(self):
        if self.job:
            return
        try:
            settings = self.settings()
            settings.validate()
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Check processing settings", str(exc))
            return
        if self.batch_videos:
            self.queued_settings = settings
            self.accept()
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
            if job.warning:
                QMessageBox.warning(self, "Project saved", job.warning)
            self.timeline = job.result
            self.processed = True
            self.accept()
            return
        self.config.setEnabled(True)
        self.key_btn.setEnabled(True)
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

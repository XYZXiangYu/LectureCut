"""Set up a mixed queue in New project and open a finished project for review."""

from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QProgressBar, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from lecturecut.batch import plan_items, run_batch
from lecturecut.gemini.gemini_keys import desktop_keys
from lecturecut.pipeline import VideoSettings
from lecturecut.ui.key_dialog import manage_key
from lecturecut.ui.new_video import MEDIA_FILTER, VIDEO_FILTER, NewVideoDialog, hint
from lecturecut.ui.player_widgets import AMBER, MINT, SOFT, STYLE, button, icon
from lecturecut.ui.slide_setup import NewSlidesDialog


class BatchJob(QThread):
    progress = Signal(int, int, str)
    completed = Signal(int, str)

    def __init__(self, items, key):
        super().__init__()
        self.items = tuple(items)
        self._key = key
        self.last = None

    def report(self, index, percent, text):
        if self.last != (index, percent, text):
            self.last = index, percent, text
            self.progress.emit(index, percent, text)

    def run(self):
        try:
            run_batch(self.items, self.report, self.completed.emit, self.isInterruptionRequested,
                      api_key=self._key)
        finally:
            self._key = None


class BatchDialog(QDialog):
    def __init__(self, parent=None, video=None):
        super().__init__(parent)
        self.setWindowTitle("Batch processing · Lecture Cut")
        self.setWindowIcon(icon("logo", MINT))
        self.setStyleSheet(STYLE + """
            QDialog {background:#101318;}
            QTableWidget {background:#151a21; border:1px solid #303844; border-radius:9px;
                          selection-background-color:#24413f; selection-color:white; outline:none;}
            QTableWidget::item {border-bottom:1px solid #252c37; padding:0 6px;}
            QHeaderView::section {background:#202733; color:#b6c1d1; font-weight:600;
                                  border:none; padding:8px; text-align:left;}
        """)
        self.resize(880, 570)
        self.directory = str(video or "")
        self.items = []
        self.job = self.timeline = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        header = QHBoxLayout()
        header.addWidget(QLabel("Batch processing", objectName="brand"))
        header.addStretch()
        self.key = button("Gemini API key", self.configure_key, "key")
        header.addWidget(self.key)
        layout.addLayout(header)
        layout.addWidget(hint("Choose a task and select one or more recordings. Projects run from top to bottom. "
                              "Original recordings stay in place."))
        actions = QHBoxLayout()
        self.add_buttons = []
        for title, glyph in (("Edit video", "cut"), ("Transcribe", "captions"), ("Match slides", "slides")):
            add = button(title, lambda checked=False, task=title: self.add(task), glyph, color=MINT)
            self.add_buttons.append(add)
            actions.addWidget(add)
        actions.addStretch()
        self.count = QLabel(objectName="sub")
        actions.addWidget(self.count)
        layout.addLayout(actions)

        table = self.table = QTableWidget(0, 5)
        table.setAccessibleName("Project queue")
        table.setHorizontalHeaderLabels(["#", "Recording", "Task", "Gemini receives", "Status"])
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setShowGrid(False)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(38)
        header = table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        table.itemSelectionChanged.connect(self.selection)
        table.cellDoubleClicked.connect(self.open_selected)
        layout.addWidget(table, 1)

        controls = QHBoxLayout()
        self.up = button("Move up", lambda: self.reorder(-1))
        self.down = button("Move down", lambda: self.reorder(1))
        self.remove = button("Remove", self.remove_selected)
        for control in (self.up, self.down, self.remove):
            controls.addWidget(control)
        controls.addStretch()
        self.open_btn = button("Open project", self.open_selected, "open")
        controls.addWidget(self.open_btn)
        layout.addLayout(controls)
        self.detail = hint()
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.detail)
        self.notice = hint()
        layout.addWidget(self.notice)
        self.confirm = QCheckBox("I meet the Gemini terms and have permission to send all the material listed above.")
        self.confirm.toggled.connect(self.enable_start)
        layout.addWidget(self.confirm)
        self.stage = QLabel(objectName="title")
        self.stage.setTextFormat(Qt.PlainText)
        self.stage.setWordWrap(True)
        layout.addWidget(self.stage)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(9)
        layout.addWidget(self.bar)
        footer = QHBoxLayout()
        footer.addStretch()
        self.cancel = button("Close", self.reject)
        self.start = button("Start batch", self.run, "play", style="primary", color="#10322d")
        footer.addWidget(self.cancel)
        footer.addWidget(self.start)
        layout.addLayout(footer)
        self.refresh()

    def add(self, task):
        paths, _ = QFileDialog.getOpenFileNames(self, f"{task} · Select recordings", self.directory,
                                                MEDIA_FILTER if task == "Transcribe" else VIDEO_FILTER)
        if not paths:
            return
        videos = tuple(Path(p).resolve() for p in paths)
        self.directory = str(videos[0].parent)
        reserved = {item.settings.folder for item in self.items}
        if task == "Match slides":
            dialog = NewSlidesDialog(self, batch_videos=videos, reserved=reserved)
        else:
            dialog = NewVideoDialog(self, transcript_only=task == "Transcribe",
                                    batch_videos=videos, reserved=reserved)
        try:
            if not dialog.exec():
                return
            pdfs = ()
            if task == "Match slides":
                pdfs = tuple(Path(p).resolve() for p in dialog.paths)
                settings = VideoSettings(videos[0], Path(dialog.folder.text().strip()).expanduser().resolve(),
                                         transcript_only=dialog.transcribe.isChecked(), semantic=False)
            else:
                settings = dialog.queued_settings
            self.items.extend(plan_items(videos, settings, pdfs=pdfs, reserved=reserved))
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Could not add projects", str(exc))
            return
        finally:
            dialog.deleteLater()
        self.refresh(len(self.items) - len(videos))

    def refresh(self, selected=0):
        self.confirm.setChecked(False)
        self.stage.hide()
        self.bar.hide()
        self.table.setRowCount(len(self.items))
        for row, item in enumerate(self.items):
            state = ("Review" if item.detail else "Done") if item.result else "Queued"
            for col, value in enumerate((str(row + 1), item.settings.video.name, item.action,
                                         " + ".join(item.cloud_inputs) or "Offline", state)):
                cell = QTableWidgetItem(value)
                if col == 1:
                    cell.setToolTip(str(item.settings.video))
                self.table.setItem(row, col, cell)
            self.status(row, state)
        if self.items:
            self.table.selectRow(min(selected, len(self.items) - 1))
        self.start.setText("Start batch")
        self.update_controls()

    def selection(self):
        row = self.table.currentRow()
        item = self.items[row] if 0 <= row < len(self.items) else None
        idle = self.job is None
        self.up.setEnabled(idle and row > 0)
        self.down.setEnabled(idle and 0 <= row < len(self.items) - 1)
        self.remove.setEnabled(idle and item is not None)
        self.open_btn.setEnabled(idle and bool(item and item.result))
        if item:
            text = str(item.settings.folder)
            if item.pdfs:
                text += "   ·   " + ", ".join(p.name for p in item.pdfs)
            if item.detail:
                text += "\n" + item.detail
            self.detail.setText(text)
        else:
            self.detail.setText("Add a task above to start your queue.")

    def reorder(self, offset):
        row = self.table.currentRow()
        self.items.insert(row + offset, self.items.pop(row))
        self.refresh(row + offset)

    def remove_selected(self):
        row = self.table.currentRow()
        self.items.pop(row)
        self.refresh(row)

    def configure_key(self):
        manage_key(self)
        self.update_controls()

    def update_controls(self):
        idle = self.job is None
        for control in self.add_buttons + [self.key, self.confirm]:
            control.setEnabled(idle)
        pending = [item for item in self.items if not item.result]
        self.count.setText(f"{len(pending)} queued   ·   {len(self.items) - len(pending)} ready")
        self.cloud = any(item.cloud_inputs for item in pending)
        self.confirm.setVisible(self.cloud and idle)
        self.notice.setVisible(self.cloud and idle)
        if self.cloud:
            try:
                source = desktop_keys.current()[1]
            except RuntimeError:
                source = "Use a session key"
            self.notice.setText(f"Gemini uses the same key for the queue ({source}). API quota applies. "
                                "Busy requests retry up to five times, at least two minutes apart.\n"
                                "18+ professional or business use only. See Gemini API key → Privacy & terms.")
        self.start.setVisible(idle)
        self.enable_start()
        self.selection()

    def enable_start(self):
        self.start.setEnabled(any(not i.result for i in self.items) and
                              (not self.cloud or self.confirm.isChecked()))

    def run(self):
        if self.job or not self.start.isEnabled():
            return
        key = None
        if self.cloud:
            try:
                key = desktop_keys.current()[0]
                if not key:
                    self.configure_key()
                    key = desktop_keys.current()[0]
            except RuntimeError as exc:
                QMessageBox.warning(self, "Cannot read key", str(exc))
                return
            if not key:
                return
        self.job = BatchJob(self.items, key)
        self.job.progress.connect(self.progress)
        self.job.completed.connect(self.completed)
        self.job.finished.connect(self.finished_job)
        for index, item in enumerate(self.items):
            if not item.result:
                self.status(index, "Queued")
        self.stage.setText("Starting batch…")
        self.stage.show()
        self.bar.setValue(0)
        self.bar.show()
        self.cancel.setText("Stop batch")
        self.update_controls()
        self.job.start()

    def status(self, row, state):
        cell = self.table.item(row, 4)
        cell.setText(state)
        color = MINT if state == "Done" else AMBER if state in ("Failed", "Skipped", "Review") else SOFT
        cell.setForeground(QColor(color))
        cell.setToolTip(self.items[row].detail or state)

    def progress(self, row, percent, text):
        if self.job and not self.job.isInterruptionRequested():
            self.status(row, f"{percent}%")
            self.stage.setText(f"{row + 1} / {len(self.items)}   ·   {self.items[row].settings.video.name}   ·   {text}")
            self.bar.setValue(percent)

    def completed(self, row, state):
        self.status(row, state)
        if not self.items[row].result and not self.items[row].cloud_inputs:
            self.table.item(row, 3).setText("Offline")
        ready = sum(bool(i.result) for i in self.items)
        self.count.setText(f"{ready} of {len(self.items)} ready")
        self.selection()

    def finished_job(self):
        self.job.deleteLater()
        self.job = None
        self.cancel.setText("Close")
        self.cancel.setEnabled(True)
        self.bar.hide()
        self.confirm.setChecked(False)
        ready = sum(bool(i.result) for i in self.items)
        self.stage.setText(f"{ready} of {len(self.items)} projects ready. Select a row for details.")
        self.start.setText("Retry unfinished")
        self.update_controls()

    def open_selected(self):
        if self.open_btn.isEnabled():
            self.timeline = self.items[self.table.currentRow()].result
            self.accept()

    def reject(self):
        if self.job:
            self.job.requestInterruption()
            self.cancel.setEnabled(False)
            self.stage.setText("Stopping after the current operation…")
        else:
            super().reject()

    def closeEvent(self, event):
        if self.job:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

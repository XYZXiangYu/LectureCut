"""Keyless chat handoff, optional provider jobs and verbatim review in the player."""

from __future__ import annotations

from bisect import bisect_right
from threading import Event

from PySide6.QtCore import QSignalBlocker, QThread, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QLabel, QPlainTextEdit, QProgressBar,
    QSizePolicy, QSpinBox, QSplitter, QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from annotations import Notebook
from gemini_keys import PROVIDERS, provider_keys, safe_error
from key_dialog import manage_key, note
from note_api import OPTIONS, NoteAPI
from player_widgets import AMBER, STYLE, button
from slide_panel import PageView
from slide_setup import row


def text_area(name, readonly=True):
    text = QPlainTextEdit()
    text.setAccessibleName(name)
    text.setReadOnly(readonly)
    text.setMinimumHeight(72)
    text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
    return text


def primary(title, action):
    return button(title, action, style="primary", color="#10322d")


class NoteJob(QThread):
    progress = Signal(str)

    def __init__(self, book, provider, key, model, review_model, images, large, limit, drafts_only):
        super().__init__()
        self.book = book
        self.limit, self.drafts_only = limit, drafts_only
        self.cancelled = Event()
        self.api = NoteAPI(provider, key, model=model, review_model=review_model,
                           images=images, large=large, wait=self.wait_quota)
        self.error = ""

    def wait_quota(self, seconds):
        self.progress.emit(f"Waiting {seconds:.0f} seconds for the local Gemini request budget…")
        if self.cancelled.wait(seconds):
            raise InterruptedError()

    def run(self):
        try:
            self.book.run(self.api, self.limit, drafts_only=self.drafts_only,
                          cancelled=self.cancelled.is_set, progress=self.progress.emit)
        except InterruptedError:
            pass
        except Exception as exc:
            self.error = safe_error(exc, self.api._key)


class NoteDialog(QDialog):
    def __init__(self, parent, track, page=None):
        super().__init__(parent)
        self.book = Notebook(track)
        self.task = self.job = None
        self.setWindowTitle("Slide notes · Lecture Cut")
        self.setStyleSheet(STYLE + """
            QDialog {background:#101318;}
            QTabWidget::pane {background:#191e26; border:1px solid #2b333e; border-radius:8px;}
            QTabBar::tab {background:#171b22; color:#adb7c9; padding:9px 16px;}
            QTabBar::tab:selected {background:#284b48; color:#8defd7;}
            QPlainTextEdit {background:#11161e; color:#e4e9f1; border:1px solid #303844;
                            border-radius:7px; padding:7px; font-size:14px;}
            QProgressBar {background:#2b3340; border:0; border-radius:3px; height:5px;}
            QProgressBar::chunk {background:#5ee4c5; border-radius:3px;}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(9)
        self.stats = note("", "saved")
        self.stats.setWordWrap(False)
        row(root, note("Slide notes", "brand"), None, self.stats)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(5)
        self.progress.setTextVisible(False)
        root.addWidget(self.progress)
        self.overview = note("")
        root.addWidget(self.overview)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.manual = self.tab("Copy && paste")
        self.setup_manual()
        self.cloud = self.tab("Use an API")
        self.setup_cloud()
        self.read = self.tab("Read notes")
        self.setup_read(page)
        self.status = note("No automatic uploads. Saved batches stay in the project folder.")
        self.stop = button("Stop after request", self.cancel)
        self.close_btn = button("Close", self.reject)
        row(root, self.status, None, self.stop, self.close_btn).setStretch(0, 1)
        self.resize(960, 690)
        self.refresh()
        if not self.task:
            self.tabs.setCurrentIndex(2)

    def tab(self, label):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)
        self.tabs.addTab(widget, label)
        return layout

    def setup_manual(self):
        layout = self.manual
        self.current = note("", "title")
        self.copy_btn = primary("Copy prompt", self.copy_prompt)
        self.single = QCheckBox("One page at a time")
        self.single.setToolTip("Use shorter prompts when a chat service cuts off a long answer.")
        self.single.toggled.connect(self.resize_prompt)
        self.full = QCheckBox("Large batches")
        self.full.setToolTip("Use the whole lecture when it fits. Your chat must support long replies.")
        self.full.toggled.connect(self.resize_prompt)
        row(layout, self.current, None, self.single, self.full, self.copy_btn).setStretch(0, 1)
        self.instructions = note("Paste the prompt into a new chat. Bring the full reply back here. After the drafts, "
                                 "a second pass checks for omissions. Share only permitted slide text and original "
                                 "speech, including cut passages. Prompts contain no images or API keys.")
        layout.addWidget(self.instructions)
        self.prompt = text_area("Prompt for your assistant")
        layout.addWidget(self.prompt, 2)
        self.paste_btn = button("Paste response", self.paste)
        self.fix = button("Copy fix request", self.request_fix)
        self.clear = button("Clear", self.clear_reply)
        self.raw = QCheckBox("Show JSON")
        self.raw.toggled.connect(self.toggle_raw)
        self.response_title = note("Assistant response", "title")
        row(layout, self.response_title, None, self.raw, self.clear, self.fix, self.paste_btn)
        self.reply = text_area("Assistant response", readonly=False)
        self.reply.setPlaceholderText("Paste the complete answer here. Lecture Cut checks it before saving.")
        self.reply.textChanged.connect(self.validate)
        self.preview = text_area("Preview of proposed notes")
        self.responses = QStackedWidget()
        self.responses.addWidget(self.reply)
        self.responses.addWidget(self.preview)
        layout.addWidget(self.responses, 3)
        self.feedback = note("")
        self.save_btn = primary("Save and continue", self.import_reply)
        row(layout, self.feedback, None, self.save_btn).setStretch(0, 1)

    def setup_cloud(self):
        layout = self.cloud
        self.provider = QComboBox()
        for key, name in PROVIDERS.items():
            self.provider.addItem(name, key)
        self.keys = button("API key…", self.manage_key, "key")
        row(layout, note("Provider", "title"), self.provider, self.keys).setStretch(1, 1)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setAccessibleName("Draft model")
        self.review_model = QComboBox()
        self.review_model.setEditable(True)
        self.review_model.setAccessibleName("Review model")
        line = row(layout, note("Draft"), self.model, note("Review"), self.review_model)
        line.setStretch(1, 1)
        line.setStretch(3, 1)
        self.details = note("")
        layout.addWidget(self.details)
        self.images = QCheckBox("Include images of the matched PDF pages for diagrams and formulas")
        self.images.setChecked(True)
        self.drafts = QCheckBox("Pause after generating drafts")
        self.large = QCheckBox("Combine pages into one request per pass when they fit the Gemini budget")
        self.large.toggled.connect(self.reset_consent)
        layout.addWidget(self.large)
        layout.addWidget(self.images)
        layout.addWidget(self.drafts)
        self.limit = QSpinBox()
        self.limit.setRange(1, 100)
        self.limit.setValue(14)
        self.limit.setAccessibleName("Maximum API requests in this run")
        self.estimate = note("")
        row(layout, QLabel("Call limit"), self.limit, self.estimate).setStretch(2, 1)
        layout.addStretch()
        layout.addWidget(note("Requests include original speech, slide text and, during review, the saved notes. "
                              "No recording or full PDF is uploaded. Only use authorized content. API charges "
                              "depend on your account. Local pacing cannot determine your billing tier."))
        self.consent = QCheckBox()
        layout.addWidget(self.consent)
        self.start = primary("Generate notes", self.run_api)
        layout.addWidget(self.start)
        self.provider.currentIndexChanged.connect(self.change_provider)
        self.model.currentTextChanged.connect(self.reset_consent)
        self.review_model.currentTextChanged.connect(self.reset_consent)
        self.limit.valueChanged.connect(self.reset_consent)
        self.drafts.toggled.connect(self.reset_consent)
        self.images.toggled.connect(self.reset_consent)
        self.consent.toggled.connect(self.update_run)
        self.change_provider()

    def setup_read(self, current):
        layout = self.read
        self.page = QComboBox()
        self.page.setAccessibleName("Page transcript and annotations")
        for p in self.book.packets:
            label = "General discussion"
            if p.page:
                deck = p.name.split("P")[0][1:]
                part = f"   ·   Part {p.name.split('_')[1]}" if "_" in p.name else ""
                label = f"PDF {deck}   ·   Page {p.page.number}" + part
            label += f"   ·   {p.words:,} words"
            self.page.addItem(label)
            if p.page == current:
                self.page.setCurrentIndex(self.page.count()-1)
        self.original = QCheckBox("Show every source passage")
        row(layout, self.page, self.original, button("Copy text", self.copy_notes)).setStretch(0, 1)
        self.topic = QComboBox()
        self.topic.setAccessibleName("Jump to note")
        self.topic.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.topic.setMinimumContentsLength(12)
        self.passage_index = None
        row(layout, self.topic, button("Find in transcript", self.locate)).setStretch(0, 1)
        self.slide = PageView()
        self.slide.setAccessibleName("Matched PDF with selected note highlighted")
        self.slide.setToolTip("Enlarge this PDF page")
        self.slide.clicked.connect(lambda: self.slide.enlarge(self.page.currentText()))
        self.base_page = QPixmap()
        self.displayed = None
        self.output = text_area("Notes with timestamps")
        split = QSplitter(Qt.Horizontal)
        split.addWidget(self.slide)
        split.addWidget(self.output)
        split.setSizes([420, 470])
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)
        self.anchor_label = note("")
        layout.addWidget(self.anchor_label)
        layout.addWidget(note("Click a note to highlight its suggested location. Click the slide to enlarge it. "
                              "Check important details against the original speech."))
        self.page.currentIndexChanged.connect(self.show_page)
        self.original.toggled.connect(lambda: self.show_page(keep_index=True))
        self.topic.currentIndexChanged.connect(self.seek_note)
        self.output.cursorPositionChanged.connect(self.select_note)
        self.tabs.currentChanged.connect(self.highlight)

    def resize_prompt(self):
        self.refresh()
        self.status.setText("Prompt size changed. Copy the new prompt. Saved notes are unchanged.")

    def refresh(self):
        counts = self.book.coverage()
        single = self.single.isChecked()
        groups = self.book.plan(single=single, large=self.full.isChecked())
        drafts, audits = self.book.remaining(groups)
        self.task = next(self.book.tasks(groups=groups), None)
        total = len(groups)*2
        self.progress.setRange(0, total)
        self.progress.setValue(total - drafts - audits)
        self.stats.setText(f"{counts['cited']:,} of {counts['passages']:,} passages cited   ·   "
                           f"{counts['words']:,} source words")
        self.overview.setText(f"Notes {counts['notes']}   ·   Revisions {counts['corrections']}   ·   "
                              f"Slide checks {counts['review']}   ·   Uncertain passages {counts['uncertain']}   ·   "
                              f"Batches left   {drafts} draft / {audits} review")
        if self.task:
            packets = self.task.packets
            first, last = packets[0], packets[-1]
            group = next(i for i, g in enumerate(groups, 1) if first in g)
            label = ", ".join(self.task.names)
            if first.page and all(p.page and p.page.deck == first.page.deck for p in packets):
                deck = first.name.split("P")[0][1:]
                numbers = [p.page.number for p in packets]
                if len(numbers) > 1 and numbers == list(range(numbers[0], numbers[-1]+1)):
                    label = f"PDF {deck}, pages {numbers[0]}–{numbers[-1]}"
            stage = "Verify" if self.task.audit else "Draft"
            self.current.setText(f"{stage} {group} of {len(groups)}   ·   {label}")
        else:
            self.current.setText("All batches reviewed")
        self.prompt.setPlainText(self.task.prompt() if self.task else "Your notes are available under Read notes.")
        self.reply.clear()
        for w in (self.copy_btn, self.paste_btn, self.reply):
            w.setEnabled(bool(self.task))
        self.stop.hide()
        self.consent.setChecked(False)
        self.validate()
        self.show_page()
        self.reset_consent()

    def copy_prompt(self):
        try:
            self.book.check(self.task)
        except Exception as exc:
            self.status.setText(safe_error(exc))
            return
        QApplication.clipboard().setText(self.task.prompt())
        self.status.setText("Prompt copied. Paste into a new chat, then copy the entire answer back here.")

    def paste(self):
        text = QApplication.clipboard().text()
        if not text.strip():
            self.status.setText("The clipboard has no text. Copy the full reply first.")
            return
        self.raw.setChecked(False)
        self.reply.setPlainText(text)

    def clear_reply(self):
        self.reply.clear()
        self.reply.setFocus()
        self.status.setText("Response cleared. Saved batches are unchanged.")

    def toggle_raw(self):
        preview = not self.raw.isHidden() and not self.raw.isChecked()
        self.responses.setCurrentWidget(self.preview if preview else self.reply)
        self.response_title.setText("Preview" if preview else "Assistant response")

    def validate(self):
        self.fix.hide()
        self.save_btn.setEnabled(False)
        self.feedback.setStyleSheet("")
        reply = self.reply.toPlainText().strip()
        self.single.setEnabled(bool(self.task) and not reply and not self.full.isChecked())
        self.full.setEnabled(bool(self.task) and not reply and not self.single.isChecked())
        self.clear.setVisible(bool(reply))
        self.raw.hide()
        self.toggle_raw()
        if not reply or not self.task:
            self.raw.setChecked(False)
            self.preview.clear()
            self.feedback.setText("Only saved batches count toward progress." if self.task else "No replies needed.")
            return
        try:
            parsed = self.task.parse(reply)
        except ValueError as exc:
            self.feedback.setStyleSheet("color:" + AMBER)
            self.feedback.setText(str(exc))
            self.status.setText("Copy a fix request for the same chat, or clear the response to start again.")
            self.fix.show()
            return
        n = sum(len(rows) for rows in parsed.values())
        if self.task.audit:
            message = f"Valid review with {n} proposed changes."
        else:
            missing = sum(len(p.indices) for p in self.task.packets) - sum(
                row["last"]-row["first"]+1 for rows in parsed.values() for row in rows)
            message = f"{n} notes. {missing} passages without notes."
            if missing:
                self.feedback.setStyleSheet("color:" + AMBER)
                message += " The review will check gaps."
        self.feedback.setText(message)
        lines = []
        for name, rows in parsed.items():
            for r in rows:
                lines += [f"{name}   ·   {r['first']}–{r['last']}   ·   {r['kind']}",
                          r['title'], r['body']]
                if self.task.audit:
                    lines.append("Reason for change · " + r['reason'])
                lines.append("")
        self.preview.setPlainText("\n".join(lines) or "The reviewer proposed no changes.")
        self.raw.show()
        self.toggle_raw()
        self.status.setText("Check the preview before saving. The original passages are available under Read notes.")
        self.save_btn.setEnabled(True)

    def request_fix(self):
        QApplication.clipboard().setText(self.task.fix_request(self.feedback.text()))
        self.status.setText("Correction request copied. Paste it into the same chat and bring back the full reply.")

    def import_reply(self):
        try:
            self.book.accept(self.task, self.reply.toPlainText())
        except Exception as exc:
            self.status.setText(safe_error(exc))
            return
        done = self.task.label
        self.refresh()
        self.status.setText(f"Saved {done}." + (" Copy the next prompt when ready." if self.task else ""))
        if not self.task:
            self.tabs.setCurrentIndex(2)

    def show_page(self, *, keep_index=False):
        packet = self.book.packets[self.page.currentIndex()]
        index = max(0, self.topic.currentIndex()) if keep_index else 0
        self.starts = []
        parts = []
        block = 0
        with QSignalBlocker(self.topic), QSignalBlocker(self.output):
            self.topic.clear()
            for item, text in self.book.page_sections(packet, include_original=self.original.isChecked()):
                if item:
                    self.starts.append(block)
                    self.topic.addItem(f"{len(self.starts)}   ·   {item['title']}", item)
                parts.append(text)
                block += text.count("\n") + 2
            self.output.setPlainText("\n\n".join(parts))
            self.topic.setCurrentIndex(min(index, len(self.starts)-1))
        if index:
            self.seek_note()
        else:
            self.highlight()

    def seek_note(self):
        i = self.topic.currentIndex()
        if i >= 0:
            block = self.output.document().findBlockByNumber(self.starts[i])
            with QSignalBlocker(self.output):
                self.output.setTextCursor(QTextCursor(block))
                self.output.centerCursor()
            self.highlight()

    def select_note(self):
        block = self.output.textCursor().blockNumber()
        i = max(0, bisect_right(self.starts, block)-1)
        if i != self.topic.currentIndex():
            with QSignalBlocker(self.topic):
                self.topic.setCurrentIndex(i)
            self.highlight()

    def highlight(self):
        if self.tabs.currentIndex() != 2 or not self.topic.currentData():
            return
        packet = self.book.packets[self.page.currentIndex()]
        page = packet.page
        self.slide.setVisible(page is not None)
        if not page:
            self.anchor_label.setText("General discussion has no assigned slide.")
            return
        if page != self.displayed:
            try:
                deck = next(d for d in self.book.track.slides.alignment.decks if d.id == page.deck)
                self.slide.render(deck.verify(self.book.track.folder), page.number)
            except Exception as exc:
                self.slide.display(message=safe_error(exc))
                self.anchor_label.setText("The original passages are still available.")
                return
            self.base_page = self.slide.page
            self.displayed = page
        target = self.topic.currentData()["anchor"]
        image = QPixmap(self.base_page)
        self.anchor_label.setText("This note refers to the whole page.")
        for label, (x, y, right, bottom), text in packet.elements:
            if target == label:
                w, h = image.width()/1000, image.height()/1000
                painter = QPainter(image)
                painter.setPen(QPen(QColor("#00796b"), 5))
                painter.setBrush(QColor(48, 225, 175, 62))
                painter.drawRect(round(x*w)-5, round(y*h)-5, round((right-x)*w)+10, round((bottom-y)*h)+10)
                painter.end()
                self.anchor_label.setText(f"Suggested location   ·   {label}   ·   {text[:95]}")
                break
        self.slide.display(image)

    def locate(self):
        packet = self.book.packets[self.page.currentIndex()]
        self.passage_index = packet.indices[self.topic.currentData()["first"]-1]
        self.accept()

    def copy_notes(self):
        QApplication.clipboard().setText(self.output.toPlainText())
        self.status.setText("Page text copied.")

    def change_provider(self):
        key = self.provider.currentData()
        self.large.setVisible(key == "gemini")
        for box in (self.model, self.review_model):
            box.clear()
            box.setEditable(key != "gemini")
        if key == "gemini":
            self.model.addItem("Gemini Helium")
            self.review_model.addItem("Gemini 4 Hydrogen")
            self.details.setText("Per model on this installation, up to 4 requests and 190,000 estimated input "
                                 "tokens per 62 seconds, 20 attempts per Pacific day. Verify your project in AI "
                                 "Studio. Only use for eligible projects under Google's terms.")
        else:
            self.model.addItems(OPTIONS[key])
            self.review_model.addItem("Same as draft")
            self.review_model.addItems(OPTIONS[key])
            self.details.setText("Choose or type models that support structured JSON. You can use a cheaper "
                                 "draft model and a different reviewer. API billing is separate from a chat "
                                 "subscription. Lecture Cut never switches providers automatically.")
        self.reset_consent()

    def manage_key(self):
        self.reset_consent()
        manage_key(self, self.provider.currentData())

    def reset_consent(self):
        self.consent.setChecked(False)
        self.consent.setText("I authorize these uploads and any API charges from " + self.provider.currentText())
        self.update_run()

    def update_run(self):
        large = self.provider.currentData() == "gemini" and self.large.isChecked()
        groups = self.book.plan(large=large, images=self.images.isChecked())
        drafts, audits = self.book.remaining(groups)
        total = drafts + (0 if self.drafts.isChecked() else audits)
        self.estimate.setText(f"{min(total, self.limit.value())} planned now   ·   {total} estimated for this mode")
        self.review_model.setEnabled(not self.drafts.isChecked())
        self.start.setText("Generate and review" if drafts and not self.drafts.isChecked()
                           else "Generate drafts" if drafts else "Review notes")
        self.start.setEnabled(bool(total and self.consent.isChecked() and not self.job))

    def run_api(self):
        if self.job or not self.consent.isChecked():
            return
        if self.reply.toPlainText().strip():
            self.status.setText("Save or clear the pending pasted response before sending API requests.")
            self.tabs.setCurrentIndex(0)
            return
        provider = self.provider.currentData()
        model = "" if provider == "gemini" else self.model.currentText().strip()
        review = self.review_model.currentText().strip()
        if provider == "gemini" or review == "Same as draft" or self.drafts.isChecked():
            review = ""
        if provider != "gemini" and not model:
            self.status.setText("Choose a draft model before sending requests.")
            return
        try:
            key, _ = provider_keys[provider].current()
            self.job = NoteJob(self.book, provider, key, model, review, self.images.isChecked(),
                               provider == "gemini" and self.large.isChecked(), self.limit.value(),
                               self.drafts.isChecked())
        except Exception as exc:
            self.status.setText(safe_error(exc))
            return
        self.job.progress.connect(self.status.setText)
        self.job.finished.connect(self.finished_run)
        self.tabs.setEnabled(False)
        self.close_btn.setEnabled(False)
        self.stop.setEnabled(True)
        self.stop.show()
        self.job.start()

    def cancel(self):
        if self.job:
            self.stop.setEnabled(False)
            self.status.setText("Stopping after the current request. Completed batches will be saved.")
            self.job.cancelled.set()

    def finished_run(self):
        job, self.job = self.job, None
        self.tabs.setEnabled(True)
        self.close_btn.setEnabled(True)
        self.refresh()
        self.status.setText(job.error or ("Stopped. Saved batches are safe." if job.cancelled.is_set()
                                          else f"Saved results from {job.api.calls} API requests."))
        if not self.task:
            self.tabs.setCurrentIndex(2)
        job.deleteLater()

    def reject(self):
        if self.job:
            self.cancel()
        else:
            super().reject()

    def closeEvent(self, event):
        if self.job:
            self.cancel()
            event.ignore()
        else:
            super().closeEvent(event)

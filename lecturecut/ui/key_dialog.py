"""Local-only credential management and an illustrated, account-free AI Studio guide."""

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QTabWidget, QVBoxLayout, QWidget,
)

from lecturecut.gemini.gemini_keys import desktop_keys
from lecturecut.ui.player_widgets import MINT, STYLE, button, icon

STUDIO = "https://aistudio.google.com/apikey"
TERMS = "https://aistudio.google.com/docs/terms"
PRIVACY = "https://aistudio.google.com/docs/interactions-overview#data-storage-retention"


def note(text, name="sub"):
    label = QLabel(text, objectName=name)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


def guide_step(layout, title, caption, left, right, glyph):
    """Illustrate only the relevant controls, without shipping account screenshots."""
    layout.addWidget(note(title, "title"))
    frame = QFrame(objectName="example")
    row = QHBoxLayout(frame)
    row.setContentsMargins(14, 6, 9, 6)
    row.addWidget(QLabel(left))
    row.addStretch()
    highlight = QFrame(objectName="exampleAction")
    action = QHBoxLayout(highlight)
    action.setContentsMargins(9, 4, 9, 4)
    symbol = QLabel()
    symbol.setPixmap(icon(glyph, MINT).pixmap(19, 18))
    action.addWidget(symbol)
    action.addWidget(QLabel(right))
    row.addWidget(highlight)
    layout.addWidget(frame)
    layout.addWidget(note(caption))


class KeyDialog(QDialog):
    def __init__(self, parent=None, *, store=desktop_keys):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Gemini API key · Lecture Cut")
        self.setWindowIcon(icon("key", MINT))
        self.setStyleSheet(STYLE + """
            QDialog {background:#101318;}
            QTabWidget::pane {background:#191e26; border:1px solid #2b333e; border-radius:8px;}
            QTabBar::tab {background:#171b22; color:#adb7c9; padding:9px 16px;}
            QTabBar::tab:selected {background:#284b48; color:#8defd7;}
            #example {background:#151515; border:1px solid #363b44; border-radius:7px;}
            #exampleAction {background:#253836; border:1px solid #4d9d8c; border-radius:6px;}
        """)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)
        outer.addWidget(note("Gemini API key", "brand"))
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        main = self.page("Your key")
        self.source = note("", "saved")
        main.addWidget(self.source)
        main.addWidget(note("Use a dedicated key for your own eligible professional or business project. "
                            "Never use a classmate’s key or share your key with the maintainer."))
        self.field = QLineEdit(placeholderText="Paste your Gemini API key")
        self.field.setEchoMode(QLineEdit.Password)
        self.field.setAccessibleName("New Gemini API key")
        self.field.setInputMethodHints(Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhHiddenText)
        self.field.setDragEnabled(False)
        main.addWidget(self.field)
        main.addWidget(note("Save key remembers it for future launches in the .env file beside Lecture Cut. "
                            "Anyone who can read that file can see the key. On a shared computer, "
                            "choose Use for this session."))
        actions = QHBoxLayout()
        self.apply_btn = button("Save key", self.apply, "key", style="primary", color="#10322d")
        self.session_btn = button("Use for this session", lambda: self.apply(session=True))
        for action in (self.apply_btn, self.session_btn):
            action.setEnabled(False)
            action.setFocusPolicy(Qt.StrongFocus)
            self.field.textChanged.connect(lambda value, b=action: b.setEnabled(bool(value.strip())))
            actions.addWidget(action)
        main.addLayout(actions)
        self.remove = button("Remove saved key", self.forget)
        main.addWidget(self.remove)
        main.addWidget(note("Removing a local key does not revoke it at Google. You can revoke or replace it in AI Studio."))
        main.addStretch()

        guide = self.page("Creation guide")
        guide_step(guide, "1   Open API keys", "In the bottom-left toolbar, select the key icon. "
                   "The AI Studio button below goes straight to the keys page.",
                   "Dashboard     ·     Documentation", "Chiavi API", "key")
        guide_step(guide, "2   Create a dedicated key", "Select Create API key at the top right. "
                   "Name it for Lecture Cut, select your authorized project and confirm.",
                   "Chiavi API", "Crea chiave API", "key")
        guide_step(guide, "3   Copy your key", "Use the copy icon on your key’s row. Paste it under Your key. "
                   "Remove it from clipboard history if enabled.",
                   "••••••••     ·     Lecture Cut", "Copia chiave API", "copy")
        guide.addWidget(note("Illustrations use the Italian labels from AI Studio. Restrict the key to the "
                             "Generative Language API and set billing alerts for the project."))
        guide.addStretch()

        privacy = self.page("Privacy && terms")
        for heading, text in [
            ("Who can use Gemini", "For developers aged 18+ using Gemini for professional or business purposes "
             "in supported regions. Consumer use is excluded. Apps directed at or likely to be used by minors "
             "are excluded. Offering an API client in the EEA, UK or Switzerland requires paid services."),
            ("What leaves the computer", "Cloud transcription sends extracted audio and optional language settings. "
             "Gemini Decision 2 receives transcript text. Requests go directly to Google using your key. "
             "Only upload material you have permission to process. No key is required for offline editing."),
            ("What Google can retain", "Unpaid services may involve human review and model improvement. "
             "Keep sensitive, personal and confidential material out of unpaid requests. Background transcription "
             "uses stored interactions. Removing the audio upload does not erase those interactions."),
            ("What stays here", "Projects retain transcripts, scores, timing data and media paths. "
             "The player checks a session key, the local .env file and the launch environment "
             "in that order. Clearing one may activate another. No key is sent to the app developer."),
        ]:
            privacy.addWidget(note(heading, "title"))
            privacy.addWidget(note(text))
        links = QHBoxLayout()
        for title, url in [("Gemini terms", TERMS), ("Google API terms", "https://developers.google.com/terms"),
                           ("Retention", PRIVACY)]:
            links.addWidget(button(title, lambda checked=False, u=url: QDesktopServices.openUrl(QUrl(u))))
        privacy.addLayout(links)
        privacy.addStretch()

        row = QHBoxLayout()
        row.addWidget(button("Open Google AI Studio", lambda: QDesktopServices.openUrl(QUrl(STUDIO)), "open"))
        row.addStretch()
        row.addWidget(button("Close", self.reject))
        outer.addLayout(row)
        self.resize(620, 550)
        self.refresh()

    def page(self, name):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 15, 16, 15)
        layout.setSpacing(9)
        self.tabs.addTab(w, name)
        return layout

    def refresh(self):
        self.saved = None
        self.active = None
        try:
            self.active = self.store.current()[1]
            self.saved = self.store.saved_key()
            can_save = True
            status = {"Environment": "Using GEMINI_API_KEY from the environment",
                      "Lecture Cut .env": "Using your saved key",
                      "This session": "Using a temporary key for this session"}.get(self.active, self.active)
        except RuntimeError as exc:
            status = str(exc)
            can_save = False
        self.source.setText(status)
        self.apply_btn.setVisible(can_save)
        (self.apply_btn if can_save else self.session_btn).setDefault(True)
        temporary = self.active == "This session"
        self.remove.setVisible(temporary or self.saved is not None)
        for action, label in (
            (self.apply_btn, "Replace saved key" if self.saved is not None else "Save key"),
            (self.remove, "Clear session key" if temporary else "Remove saved key"),
        ):
            action.setText(label)
            action.setAccessibleName(label)
            action.setToolTip(label)
        self.field.setFocus()

    def apply(self, checked=False, *, session=False):
        try:
            self.store.set(self.field.text(), remember=not session, expected=self.saved)
        except (RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "Could not use key", str(exc))
            return
        self.accept()

    def forget(self):
        if self.active == "This session":
            self.store.clear_session()
        elif self.saved is not None:
            if QMessageBox.question(self, "Remove saved key?",
                                    "Remove GEMINI_API_KEY from the local .env file?",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            try:
                self.store.forget_saved(self.saved)
            except RuntimeError as exc:
                QMessageBox.warning(self, "Could not remove key", str(exc))
        self.refresh()

    def done(self, result):
        self.saved = None
        self.field.setText("")
        super().done(result)


def manage_key(parent):
    dialog = KeyDialog(parent)
    accepted = dialog.exec()
    dialog.deleteLater()
    return accepted

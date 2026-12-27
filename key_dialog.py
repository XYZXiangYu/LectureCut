"""Local-only credential management and an illustrated, account-free AI Studio guide."""

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QTabWidget, QVBoxLayout, QWidget,
)

from gemini_keys import ENV_NAMES, PROVIDERS, desktop_keys, environment_key, provider_keys
from player_widgets import MINT, STYLE, button, icon

STUDIO = "https://aistudio.google.com/apikey"
PORTALS = {"gemini": ("Google AI Studio", STUDIO),
           "claude": ("Claude Console", "https://platform.claude.com/settings/keys"),
           "openai": ("OpenAI Platform", "https://platform.openai.com/api-keys")}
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
        name = PROVIDERS[store.provider]
        self.variable = ENV_NAMES[store.provider]
        self.setWindowTitle(f"{name} API key · Lecture Cut")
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
        outer.addWidget(note(f"{name} API key", "brand"))
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        main = self.page("Your key")
        self.source = note("", "saved")
        main.addWidget(self.source)
        main.addWidget(note("Use a dedicated key for your own eligible professional or business project. "
                            "Never use a classmate’s key or share your key with the maintainer."))
        self.field = QLineEdit(placeholderText=f"Paste your {name} API key")
        self.field.setEchoMode(QLineEdit.Password)
        self.field.setAccessibleName(f"New {name} API key")
        self.field.setInputMethodHints(Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhHiddenText)
        self.field.setDragEnabled(False)
        main.addWidget(self.field)
        self.remember = QCheckBox("Remember on this PC in Windows Credential Manager")
        self.remember.setVisible(store.can_remember and not environment_key(store.provider))
        main.addWidget(self.remember)
        if environment_key(store.provider):
            main.addWidget(note(f"The player and CLI already use {self.variable}. Paste a key here only to "
                                "override it for this player session. Your environment stays unchanged."))
        else:
            main.addWidget(note("A session key lasts until you clear it or exit. For both the player and CLI, "
                                f"set {self.variable} before starting the app."))
            if store.can_remember:
                main.addWidget(note("Leave Remember unchecked on shared computers. Other programs running as "
                                    "you may access saved Windows credentials."))
        self.apply_btn = button("Use for this session", self.apply, "key", style="primary", color="#10322d")
        self.apply_btn.setEnabled(False)
        self.field.textChanged.connect(lambda value: self.apply_btn.setEnabled(bool(value.strip())))
        self.remember.toggled.connect(self.update_action)
        self.field.returnPressed.connect(self.apply_btn.click)
        main.addWidget(self.apply_btn)
        self.remove = button("Forget key", self.forget)
        main.addWidget(self.remove)
        portal, url = PORTALS[store.provider]
        main.addWidget(note(f"You can revoke or replace your key in {portal}."))
        if store.provider != "gemini":
            main.addWidget(note("API charges may apply separately from your chat subscription. "
                                "Use an API key from the provider. Keep browser sign-ins, passwords and "
                                "session tokens out of this field. This key is only used for annotations."))
        main.addStretch()

        if store.provider == "gemini":
            self.google_guide()
        row = QHBoxLayout()
        row.addWidget(button("Open " + portal, lambda: QDesktopServices.openUrl(QUrl(url)), "open"))
        row.addStretch()
        row.addWidget(button("Close", self.reject))
        outer.addLayout(row)
        self.resize(620, 550)
        self.refresh()

    def google_guide(self):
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
             "Scoring sends transcript text. Notes can send transcript text, drafts and slide images. "
             "Only upload material you have permission to process. No key is required for offline editing."),
            ("What Google can retain", "Unpaid services may involve human review and model improvement. "
             "Keep sensitive, personal and confidential material out of unpaid requests. Background transcription "
             "uses stored interactions. Removing the audio upload does not erase those interactions."),
            ("What stays here", "Projects retain transcripts, scores, timing data and media paths. "
             "The player checks a session key, GEMINI_API_KEY, a saved Windows key and the project .env "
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

    def page(self, name):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 15, 16, 15)
        layout.setSpacing(9)
        self.tabs.addTab(w, name)
        return layout

    def refresh(self):
        try:
            self.active = self.store.current()[1]
        except RuntimeError as exc:
            self.active = str(exc)
        self.source.setText(f"Using {self.variable} from the environment" if self.active == "Environment"
                            else self.active)
        self.remove.setVisible(self.active in ("This session", "Windows Credential Manager"))
        self.remove.setText("Clear session key" if self.active == "This session" else "Forget saved Windows key")
        self.update_action()

    def update_action(self):
        self.apply_btn.setText("Save to Windows" if self.remember.isChecked() else "Use for this session")

    def apply(self):
        try:
            self.store.set(self.field.text(), self.remember.isChecked())
        except (RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "Could not use key", str(exc))
            return
        self.accept()

    def forget(self):
        if self.active == "This session":
            self.store.clear_session()
        elif self.active == "Windows Credential Manager":
            try:
                self.store.forget_windows()
            except RuntimeError as exc:
                QMessageBox.warning(self, "Could not forget key", str(exc))
        self.refresh()

    def done(self, result):
        self.field.setText("")
        super().done(result)


def manage_key(parent, provider="gemini"):
    dialog = KeyDialog(parent, store=provider_keys[provider])
    accepted = dialog.exec()
    dialog.deleteLater()
    return accepted

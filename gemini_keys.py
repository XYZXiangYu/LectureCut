"""Local Gemini credentials. Keys are never part of serializable project settings."""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import dotenv_values, set_key, unset_key

KEY_NAME = "GEMINI_API_KEY"
ENV_FILE = Path(__file__).with_name(".env")
ENDPOINT = "https://generativelanguage.googleapis.com"


def environment_key():
    return os.getenv(KEY_NAME, "").strip()


def _file_key():
    if ENV_FILE.is_file():
        value = dotenv_values(ENV_FILE, interpolate=False, encoding="utf-8-sig").get(KEY_NAME)
        if value:
            return value, "Lecture Cut .env"
    return None, "No key configured"


def configured_key():
    """CLI configuration. Never load a file into the process environment."""
    if key := environment_key():
        return key, "Environment"
    return _file_key()


def safe_error(exc, key=None):
    text = str(exc) or type(exc).__name__
    for value in (key, os.getenv("GEMINI_API_KEY"), os.getenv("GOOGLE_API_KEY")):
        if value:
            text = text.replace(value, "[redacted]")
    return re.sub(r"(?i)((?:x-goog-api-key|api_key|[?&]key)\s*[=:]\s*)[^\s&,]+",
                  r"\1[redacted]", text)[:1000]


def media_environment():
    """Do not propagate configured Google secrets to FFmpeg or ffprobe."""
    return {k: v for k, v in os.environ.items()
            if k.upper() not in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS")}


class KeyStore:
    """Desktop settings stay beside the app, separate from lecture projects."""

    def __init__(self):
        self._session = None

    def saved_key(self):
        try:
            return _file_key()[0]
        except (OSError, UnicodeError):
            raise RuntimeError("Cannot read the .env file. Use a session key.") from None

    def current(self):
        if self._session:
            return self._session, "This session"
        if key := self.saved_key():
            return key, "Lecture Cut .env"
        if key := environment_key():
            return key, "Environment"
        return None, "No key configured"

    def set(self, value, remember=False, *, expected=None):
        key = value.strip()
        if not re.fullmatch(r"[a-zA-Z0-9._~-]{16,1024}", key):
            raise ValueError("Paste the complete API key, without quotes or spaces.")
        if remember:
            self._update_file(expected, key)
            self.clear_session()
        else:
            self._session = key

    def clear_session(self):
        self._session = None

    def forget_saved(self, expected):
        if expected is not None:
            self._update_file(expected, None)

    def _update_file(self, expected, key):
        if ENV_FILE.is_symlink():
            raise RuntimeError("Cannot edit a linked .env file. Use a session key.")
        if self.saved_key() != expected:
            raise RuntimeError("The saved key changed. Reopen this dialog and try again.")
        try:
            encoding = "utf-8"
            if ENV_FILE.exists():
                with ENV_FILE.open("rb") as source:
                    if source.read(3) == bytes.fromhex("efbbbf"):
                        encoding = "utf-8-sig"
            if key is None:
                ok, _ = unset_key(ENV_FILE, KEY_NAME, encoding=encoding)
            else:
                ok, _, _ = set_key(ENV_FILE, KEY_NAME, key, quote_mode="never", encoding=encoding)
        except (OSError, UnicodeError):
            ok = False
        if not ok:
            raise RuntimeError("Cannot update the .env file. Check folder permissions or use a session key.")


desktop_keys = KeyStore()

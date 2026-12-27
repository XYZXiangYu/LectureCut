"""Local provider credentials. Keys are never part of serializable project settings."""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import dotenv_values

try:
    import win32cred
    from pywintypes import error as CredentialError
except ImportError:
    win32cred = None
    CredentialError = OSError

TARGET = "LectureCut/GeminiDeveloperAPI"
ENV_NAMES = {"gemini": "GEMINI_API_KEY", "claude": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
PROVIDERS = {"gemini": "Gemini", "claude": "Claude", "openai": "OpenAI / Codex"}
ENV_FILE = Path(__file__).with_name(".env")
ENDPOINT = "https://generativelanguage.googleapis.com"


def validate_key(provider, key):
    """Catch common copy/paste mistakes before connecting to another provider."""
    if not key or not re.fullmatch(r"[a-zA-Z0-9._~-]{16,1024}", key):
        raise ValueError(f"Paste the complete {PROVIDERS[provider]} API key, without quotes or spaces.")
    known = (("sk-ant-", "claude"), ("sk-proj-", "openai"), ("sk-svcacct-", "openai"),
             ("AIza", "gemini"), ("AQ.", "gemini"))
    for prefix, owner in known:
        if key.startswith(prefix) and owner != provider:
            raise ValueError(f"This looks like a {PROVIDERS[owner]} key. Choose the corresponding provider.")


def environment_key(provider="gemini"):
    return os.getenv(ENV_NAMES[provider], "").strip()


def _file_key(provider="gemini"):
    if ENV_FILE.is_file():
        value = dotenv_values(ENV_FILE, interpolate=False).get(ENV_NAMES[provider])
        if value:
            return value, "Project .env"
    return None, "No key configured"


def configured_key(provider="gemini"):
    """CLI configuration. Never load a file into the process environment."""
    if key := environment_key(provider):
        return key, "Environment"
    return _file_key(provider)


def safe_error(exc, key=None):
    text = str(exc) or type(exc).__name__
    for value in (key, os.getenv("GOOGLE_API_KEY"), *(os.getenv(var) for var in ENV_NAMES.values())):
        if value:
            text = text.replace(value, "[redacted]")
    return re.sub(r"(?i)((?:x-goog-api-key|x-api-key|api_key|[?&]key|authorization)\s*[=:]\s*(?:bearer\s+)?)[^\s&,]+",
                  r"\1[redacted]", text)[:1000]


def media_environment():
    """Keep cloud credentials out of FFmpeg and ffprobe."""
    return {k: v for k, v in os.environ.items()
            if k.upper() not in (*ENV_NAMES.values(), "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS")}


class KeyStore:
    """One explicit, application-specific Windows credential plus a session override."""

    def __init__(self, target=TARGET, *, provider="gemini"):
        self.target = target
        self.provider = provider
        self._session = None

    @property
    def can_remember(self):
        return win32cred is not None

    def _read_windows(self):
        if not self.can_remember:
            return None
        try:
            item = win32cred.CredRead(self.target, win32cred.CRED_TYPE_GENERIC)
            blob = item["CredentialBlob"]
            return blob if isinstance(blob, str) else blob.decode("utf-16-le")
        except CredentialError as exc:
            if exc.winerror == 1168:  # ERROR_NOT_FOUND
                return None
            raise RuntimeError("Windows Credential Manager is unavailable. Use a session key.") from None
        except UnicodeError:
            raise RuntimeError("The saved key is unreadable. Replace it or use a session key.") from None

    def current(self):
        if self._session:
            return self._session, "This session"
        if key := environment_key(self.provider):
            return key, "Environment"
        if key := self._read_windows():
            return key, "Windows Credential Manager"
        return _file_key(self.provider)

    def set(self, value, remember=False):
        key = value.strip()
        validate_key(self.provider, key)
        if not remember:
            self._session = key
            return
        if not self.can_remember:
            raise RuntimeError("Use a session key. Windows Credential Manager is unavailable.")
        try:
            win32cred.CredWrite(dict(Type=win32cred.CRED_TYPE_GENERIC, TargetName=self.target,
                                     UserName="Lecture Cut", CredentialBlob=key,
                                     Persist=win32cred.CRED_PERSIST_LOCAL_MACHINE), 0)
        except CredentialError:
            raise RuntimeError("Windows could not save the key. Uncheck Remember to use it for this session.") from None
        self._session = None

    def clear_session(self):
        self._session = None

    def forget_windows(self):
        if not self.can_remember:
            raise RuntimeError("Windows Credential Manager is unavailable.")
        try:
            win32cred.CredDelete(self.target, win32cred.CRED_TYPE_GENERIC, 0)
        except CredentialError as exc:
            if exc.winerror != 1168:
                raise RuntimeError("Windows could not remove this credential.") from None


desktop_keys = KeyStore()
provider_keys = {"gemini": desktop_keys,
                 "claude": KeyStore("LectureCut/Anthropic", provider="claude"),
                 "openai": KeyStore("LectureCut/OpenAI", provider="openai")}

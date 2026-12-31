"""Shared Gemini request pacing across recordings, desktop windows and CLI runs."""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from lecturecut.paths import APP_ROOT


DEFAULT_TPM = 50_000
DEFAULT_RPM = 200
DEFAULT_RPD = 10_000
WINDOW = 62.0
USAGE_DB = APP_ROOT / ".decision-usage.sqlite3"
TRANSCRIBE_DB = APP_ROOT / ".transcribe-usage.sqlite3"
TRANSCRIBE_TPM = 95_000
RETRY_SECONDS = 120
MAX_ATTEMPTS = 6


class QuotaExhausted(RuntimeError):
    """Further submissions need a quota reset or account change."""


class BusyExhausted(RuntimeError):
    """The service stayed busy through all attempts for this operation."""


class FailedInteraction(RuntimeError):
    """The service explicitly finished a background task without a result."""


class RequestBudget:
    """Reserve each model attempt atomically. Never store a credential or lecture content."""

    def __init__(self, tpm, rpm, path, *, rpd, label, api_key=None, wait=None, retry_wait=None):
        if min(tpm, rpm, rpd) <= 0:
            raise ValueError("TPM, RPM and RPD must be positive.")
        self.tpm, self.rpm, self.rpd, self.path = tpm, rpm, rpd, path
        self.label = label
        self.use_key(api_key)
        self.wait = wait or time.sleep
        self.retry_wait = retry_wait or self.wait

    def use_key(self, api_key):
        self.scope = hashlib.sha256(api_key.encode()).hexdigest() if api_key else ""

    def reserve(self, estimate: int) -> int:
        if not 0 < estimate <= self.tpm:
            raise ValueError("A single request exceeds the configured token budget.")
        return self._ready(estimate)

    def before_upload(self):
        # Do not send a new file during a cooldown or after hitting the daily cap.
        self._ready(0)

    def _cooldown_until(self, db):
        db.execute("CREATE TABLE IF NOT EXISTS cooldowns (scope TEXT PRIMARY KEY, until REAL)")
        row = db.execute("SELECT until FROM cooldowns WHERE scope=?", (self.scope,)).fetchone()
        return row[0] if row else 0

    def before_resume(self):
        # A status check needs no new model ticket, even at the daily cap.
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            delay = self._cooldown_until(db) - time.time()
        if delay > 0:
            self.wait(delay)

    def _ready(self, estimate):
        while True:
            with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS requests "
                           "(id INTEGER PRIMARY KEY AUTOINCREMENT, expires REAL, tokens INTEGER, "
                           "blocked_until REAL DEFAULT 0, scope TEXT DEFAULT '')")
                # Older Decision counters cannot be attributed to a key. Count them
                # against every key until they expire naturally.
                if "scope" not in {row[1] for row in db.execute("PRAGMA table_info(requests)")}:
                    db.execute("ALTER TABLE requests ADD COLUMN scope TEXT DEFAULT ''")
                db.execute("CREATE TABLE IF NOT EXISTS daily (day TEXT PRIMARY KEY, attempts INTEGER)")
                now = time.time()
                cooldown = self._cooldown_until(db)
                db.execute("DELETE FROM cooldowns WHERE until <= ?", (now,))
                today = datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles")).date().isoformat()
                bucket = f"{today}:{self.scope}" if self.scope else today
                db.execute("DELETE FROM daily WHERE day < ?", (today,))
                daily = db.execute("SELECT SUM(attempts) FROM daily WHERE day IN (?,?)", (today, bucket)).fetchone()[0]
                if daily and daily >= self.rpd:
                    raise QuotaExhausted(f"{self.label} daily request limit reached. Resume after midnight Pacific.")
                db.execute("DELETE FROM requests WHERE expires <= ? AND blocked_until <= ?", (now, now))
                count, used, oldest, blocked = db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(tokens),0), MIN(expires), "
                    "COALESCE(MAX(blocked_until),0) FROM requests WHERE scope IN ('',?)", (self.scope,)
                ).fetchone()
                ready = max(blocked, cooldown)
                if count >= self.rpm or used + estimate > self.tpm:
                    ready = max(ready, oldest)
                if ready <= now:
                    if not estimate:
                        return
                    db.execute("INSERT INTO daily VALUES(?,1) ON CONFLICT(day) DO UPDATE "
                               "SET attempts=attempts+1", (bucket,))
                    return db.execute("INSERT INTO requests(expires,tokens,scope) VALUES(?,?,?)",
                                      (now + WINDOW, estimate, self.scope)).lastrowid
                delay = ready - now
            print(f"Waiting {delay:.1f}s for {self.label} quota ({used:,} tokens, {count} requests).",
                  flush=True)
            self.wait(delay)

    def account(self, ticket: int, tokens: int, cooldown: float = 0.) -> None:
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            now = time.time()
            db.execute("INSERT OR REPLACE INTO requests(id,expires,tokens,blocked_until,scope) "
                       "VALUES(?,?,?,?,?)", (ticket, now + WINDOW, tokens, now + cooldown, self.scope))

    def cooldown(self, delay):
        # Also works for busy uploads and polls, which have no model ticket.
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS cooldowns (scope TEXT PRIMARY KEY, until REAL)")
            db.execute("INSERT INTO cooldowns VALUES(?,?) ON CONFLICT(scope) DO UPDATE "
                       "SET until=MAX(until, excluded.until)", (self.scope, time.time() + delay))


class DecisionBudget(RequestBudget):
    def __init__(self, tpm=DEFAULT_TPM, rpm=DEFAULT_RPM, path=USAGE_DB, *, rpd=DEFAULT_RPD, **options):
        super().__init__(tpm, rpm, path, rpd=rpd, label="Decisions", **options)


class TranscriptionBudget(RequestBudget):
    def __init__(self, tpm=TRANSCRIBE_TPM, rpm=30, path=None, *, rpd=300, **options):
        super().__init__(tpm, rpm, path or TRANSCRIBE_DB, rpd=rpd, label="Transcription", **options)


def retry_after(exc: Exception) -> float:
    """Read HTTP Retry-After or Google RPC RetryInfo without logging request headers."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", {}) or {}
    value = headers.get("Retry-After") or headers.get("retry-after")
    delay = 0.
    if value:
        try:
            delay = float(value)
        except ValueError:
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                delay = date.timestamp() - time.time()
            except (TypeError, ValueError, OverflowError):
                pass
    body = getattr(exc, "body", None) or getattr(exc, "details", None)
    if not isinstance(body, dict) and hasattr(response, "json"):
        try:
            body = response.json()
        except ValueError:
            body = None
    if isinstance(body, dict):
        error = body.get("error", body)
        details = error.get("details") if isinstance(error, dict) else None
        for item in details or []:
            if isinstance(item, dict) and "retryDelay" in item:
                try:
                    delay = max(delay, float(str(item["retryDelay"]).removesuffix("s")))
                except ValueError:
                    pass
    return max(0., delay) if math.isfinite(delay) else 0.


def busy_code(exc):
    """Prefer the HTTP status over incidental numbers in an error message."""
    code = (getattr(exc, "status_code", None) or getattr(exc, "code", None)
            or getattr(getattr(exc, "response", None), "status_code", None))
    if str(code).isdigit():
        return int(code)
    if str(code).lower() in ("internal", "api_error"):
        return 500
    if str(code).lower() == "deadline_exceeded":
        return 504
    text = f"{code} {exc}".lower()
    if match := re.search(r"\b(429|500|502|503|504)\b", text):
        return int(match[1])
    if any(tag in text for tag in ("resource_exhausted", "too_many_requests", "too many requests",
                                   "rate_limit_exceeded", "quota_exceeded")):
        return 429
    if any(tag in text for tag in ("unavailable", "high demand", "overloaded", "server busy")):
        return 503
    return None


def retry_busy(exc, budget, attempt, attempts=MAX_ATTEMPTS):
    """Wait only for transient failures. The caller retains the operation to retry."""
    code = busy_code(exc)
    if code not in (429, 500, 502, 503, 504):
        return False
    if code == 429:
        detail = f"{exc} {getattr(exc, 'code', '')} {getattr(exc, 'body', '')} {getattr(exc, 'details', '')}".lower()
        # Google's minute-limit errors can also contain a generic billing help link.
        if any(tag in detail for tag in ("per day", "perday", "per_day", "daily", "spend cap", "quota_exceeded",
                                        "billing disabled", "insufficient funds", "limit: 0")) or re.search(r"\brpd\b", detail):
            raise QuotaExhausted(f"{budget.label} quota exhausted. Check the daily limit or billing before retrying.") from None
    delay = max(RETRY_SECONDS, retry_after(exc))
    budget.cooldown(delay)
    if attempt >= attempts:
        reason = "rate limited" if code == 429 else "unavailable"
        raise BusyExhausted(f"Gemini is still {reason} after {attempts} attempts ({code}).") from exc
    print(f"Gemini returned {code} (attempt {attempt}/{attempts}). Retrying in {delay:g}s.", flush=True)
    (budget.wait if code == 429 else budget.retry_wait)(delay)
    return True


def api_request(send, budget, *, estimate=None, attempts=MAX_ATTEMPTS, complete=None):
    """Count submission errors and explicitly failed jobs against the same limit."""
    for attempt in range(1, attempts + 1):
        if estimate is not None:
            ticket = budget.reserve(estimate)
        try:
            response = send()
        except InterruptedError:
            raise
        except Exception as exc:
            if not retry_busy(exc, budget, attempt, attempts):
                raise
        else:
            if estimate is not None:
                used = getattr(getattr(response, "usage", None), "total_input_tokens", None)
                if isinstance(used, int) and used > 0:
                    budget.account(ticket, used)
            if complete is None:
                return response
            try:
                return complete(response)
            except FailedInteraction as exc:
                # A polling error or cancellation must leave the accepted job alone.
                if not retry_busy(exc, budget, attempt, attempts):
                    raise

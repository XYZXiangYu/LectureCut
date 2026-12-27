"""Local Gemini Decision 2 request pacing across CLI runs in this project."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo


DEFAULT_TPM = 50_000
DEFAULT_RPM = 200
DEFAULT_RPD = 10_000
WINDOW = 62.0
USAGE_DB = Path(__file__).with_name(".decision-usage.sqlite3")


class DecisionBudget:
    """Reserve each attempt before sending it. No keys or transcript data are stored."""

    def __init__(self, tpm: int = DEFAULT_TPM, rpm: int = DEFAULT_RPM, path: Path = USAGE_DB,
                 *, rpd: int = DEFAULT_RPD, wait=None, retry_wait=None, label="Decisions"):
        if min(tpm, rpm, rpd) <= 0:
            raise ValueError("TPM, RPM and RPD must be positive.")
        self.tpm, self.rpm, self.rpd, self.path = tpm, rpm, rpd, path
        self.label = label
        self.wait = wait or time.sleep
        self.retry_wait = retry_wait or self.wait

    def reserve(self, estimate: int) -> int:
        if not 0 < estimate <= self.tpm:
            raise ValueError("A single request exceeds the configured token budget.")
        while True:
            with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
                # Two CLI processes can't simultaneously spend the same token budget.
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS requests "
                           "(id INTEGER PRIMARY KEY AUTOINCREMENT, expires REAL, tokens INTEGER, "
                           "blocked_until REAL DEFAULT 0)")
                db.execute("CREATE TABLE IF NOT EXISTS daily (day TEXT PRIMARY KEY, attempts INTEGER)")
                now = time.time()
                today = datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles")).date().isoformat()
                db.execute("DELETE FROM daily WHERE day < ?", (today,))
                daily = db.execute("SELECT attempts FROM daily WHERE day=?", (today,)).fetchone()
                if daily and daily[0] >= self.rpd:
                    raise RuntimeError(f"{self.label} daily request limit reached. Resume after midnight Pacific.")
                db.execute("DELETE FROM requests WHERE expires <= ? AND blocked_until <= ?", (now, now))
                count, used, oldest, blocked = db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(tokens),0), MIN(expires), "
                    "COALESCE(MAX(blocked_until),0) FROM requests"
                ).fetchone()
                ready = blocked
                if count >= self.rpm or used + estimate > self.tpm:
                    ready = max(ready, oldest)
                if ready <= now:
                    db.execute("INSERT INTO daily VALUES(?,1) ON CONFLICT(day) DO UPDATE "
                               "SET attempts=attempts+1", (today,))
                    return db.execute("INSERT INTO requests(expires,tokens) VALUES(?,?)",
                                      (now + WINDOW, estimate)).lastrowid
                delay = ready - now
            print(f"Waiting {delay:.1f}s for {self.label} quota ({used:,} tokens, {count} requests).",
                  flush=True)
            self.wait(delay)

    def account(self, ticket: int, tokens: int, cooldown: float = 0.) -> None:
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            now = time.time()
            db.execute("INSERT OR REPLACE INTO requests(id,expires,tokens,blocked_until) "
                       "VALUES(?,?,?,?)", (ticket, now + WINDOW, tokens, now + cooldown))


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
    body = getattr(exc, "body", None)
    if not isinstance(body, dict) and hasattr(response, "json"):
        try:
            body = response.json()
        except ValueError:
            body = None
    if isinstance(body, dict):
        error = body.get("error", body)
        for item in error.get("details", []) if isinstance(error, dict) else []:
            if isinstance(item, dict) and "retryDelay" in item:
                try:
                    delay = max(delay, float(str(item["retryDelay"]).removesuffix("s")))
                except ValueError:
                    pass
    return max(0., delay)

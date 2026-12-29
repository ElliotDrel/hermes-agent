"""Durable state for Discord reconnect message recovery."""

from __future__ import annotations

import datetime as dt
import logging
import os
import sqlite3
import threading
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)

_DB_FILENAME = "discord_message_recovery.db"
_RETENTION_DAYS = 30


@dataclass
class RetryClaim:
    """Every recovery claims an ID in memory. Only a known miss also reserves a ledger row."""
    mid: str
    started: str | None = None
    handed_off: bool = False

    def handoff(self) -> None:
        self.started = None
        self.handed_off = True


class DiscordRecoveryStore:
    """Small profile-scoped SQLite ledger for completed Discord messages."""

    def __init__(self, hermes_home: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._initialized = False
        self._hermes_home = Path(hermes_home or get_hermes_home())

    def path(self) -> Path:
        directory = self._hermes_home / "gateway"
        directory.mkdir(parents=True, exist_ok=True)
        return directory / _DB_FILENAME

    def call(self, fn: Callable[[sqlite3.Connection], Any], default: Any = None) -> Any:
        try:
            with self._lock:
                path = self.path()
                conn = sqlite3.connect(path, timeout=0.1)
                try:
                    if not self._initialized:
                        self._initialize(conn)
                        self._initialized = True
                        with suppress(OSError):
                            os.chmod(path, 0o600)
                    result = fn(conn)
                    conn.commit()
                    return result
                finally:
                    conn.close()
        except Exception as exc:
            logger.warning("Discord recovery ledger unavailable: %s", exc)
            return default

    def delegation_waits(self, bot):
        return self.call(lambda db: db.execute(
            "SELECT message, chat, route, children, activity, state FROM discord_waits WHERE bot=?", (bot,)
        ).fetchall())

    def save_wait(self, bot, message, chat, route, children, activity, state):
        self.call(lambda db: db.execute(
            "INSERT OR REPLACE INTO discord_waits VALUES (?,?,?,?,?,?,?)",
            (bot, message, chat, route, children, activity, state),
        ))

    def forget_wait(self, bot, message):
        self.call(lambda db: db.execute("DELETE FROM discord_waits WHERE bot=? AND message=?", (bot, message)))

    def failed_admission(self, ids: list[str], channel: str, route: str, status: str) -> bool:
        """Mark only IDs whose native admission failed. A completed reply always wins."""
        def write(conn):
            now = dt.datetime.now(dt.UTC).isoformat()
            count = conn.executemany("""
                INSERT INTO discord_messages (message_id, channel_id, retry_route, status, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(message_id) DO UPDATE SET
                    channel_id=COALESCE(discord_messages.channel_id, excluded.channel_id),
                    retry_route=excluded.retry_route, status=excluded.status, updated_at=excluded.updated_at
                WHERE discord_messages.status NOT IN ('responded', 'resend', 'uncertain', 'stopped')
            """, [(mid, channel, route, status, now) for mid in ids]).rowcount
            if count != len(ids):
                conn.rollback()
                return False
            return True
        return self.call(write, False)

    def missing(self, channel: str, floor: int, limit: int, attempts: int) -> list[int]:
        """Discord IDs encode creation time even for batch members with no timestamp."""
        def read(conn):
            return [int(row[0]) for row in conn.execute("""
                SELECT message_id FROM discord_messages WHERE channel_id=? AND status='missing'
                AND CAST(message_id AS INTEGER)>? AND attempts<? ORDER BY CAST(message_id AS INTEGER) LIMIT ?
            """, (channel, floor, attempts, limit))]
        return self.call(read, [])

    def completed(self, ids: list[str]) -> set[str]:
        """Read a bounded history page in one query before charging the scan budget."""
        if not ids:
            return set()
        slots = ",".join("?" for _ in ids)
        return self.call(lambda conn: {row[0] for row in conn.execute(f"""
            SELECT message_id FROM discord_messages WHERE message_id IN ({slots})
            AND status='responded' AND replied=1 AND outage_response=0
        """, ids)}, set())

    def claim_retry(self, retry: RetryClaim, route: str, recovered: bool) -> bool:
        """Live delivery and history race for the same confirmed miss, on its original route."""
        def claim(conn):
            row = conn.execute("SELECT retry_route FROM discord_messages WHERE message_id=?", (retry.mid,)).fetchone()
            if not row or row[0] is None:
                return True
            started = dt.datetime.now(dt.UTC).isoformat()
            if not conn.execute("""
                UPDATE discord_messages SET status='retrying', updated_at=?
                 WHERE message_id=? AND retry_route=? AND status='missing'
            """, (started, retry.mid, route)).rowcount:
                return False
            retry.started = started
            return True
        return self.call(claim, not recovered)

    def finish_retry(self, retry: RetryClaim, status: str) -> bool:
        """Only the current preparation can release its own reservation.

        Cancellation can land after the worker wrote queued but before the event
        loop handed over the input. Handoff clears the token synchronously.
        """
        return self.call(lambda conn: conn.execute("""
            UPDATE discord_messages SET status=?
             WHERE message_id=? AND updated_at=?
               AND (status='retrying' OR (status='queued' AND ?='missing'))
        """, (status, retry.mid, retry.started, status)).rowcount == 1, False)

    def stop_retries(self, route: str) -> None:
        self.call(lambda conn: conn.execute(
            "UPDATE discord_messages SET status='stopped' WHERE status IN ('missing', 'retrying') AND retry_route=?",
            (route,)))

    def _initialize(self, conn: sqlite3.Connection) -> None:
        from hermes_state_wal import apply_wal_with_fallback
        apply_wal_with_fallback(conn, db_label="discord_recovery.db")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS discord_waits (
                bot TEXT, message TEXT, chat TEXT, route TEXT, children TEXT, activity REAL, state TEXT,
                PRIMARY KEY (bot, message)
            );
            CREATE TABLE IF NOT EXISTS discord_messages (
                message_id TEXT PRIMARY KEY, channel_id TEXT, thread_id TEXT, parent_channel_id TEXT,
                author_id TEXT, created_at TEXT, status TEXT NOT NULL,
                replied INTEGER NOT NULL DEFAULT 0, emoji_ack INTEGER NOT NULL DEFAULT 0,
                outage_response INTEGER NOT NULL DEFAULT 0, response_message_id TEXT,
                attempts INTEGER NOT NULL DEFAULT 0, last_attempt_at TEXT, last_error TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS discord_recovery_scans (
                scan_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, completed_at TEXT, status TEXT NOT NULL,
                channels TEXT NOT NULL, window_seconds REAL NOT NULL, limit_count INTEGER NOT NULL,
                scanned INTEGER NOT NULL DEFAULT 0, missed INTEGER NOT NULL DEFAULT 0,
                dispatched INTEGER NOT NULL DEFAULT 0, error TEXT
            );
            CREATE TABLE IF NOT EXISTS discord_recovery_cursors (
                channel_id TEXT PRIMARY KEY, last_message_id TEXT NOT NULL, updated_at TEXT NOT NULL
            );
        """)
        if "retry_route" not in {row[1] for row in conn.execute("PRAGMA table_info(discord_messages)")}:
            conn.execute("ALTER TABLE discord_messages ADD COLUMN retry_route TEXT")
        # A previous adapter died before handoff. Queued or uncertain writes stay fenced.
        conn.execute("UPDATE discord_messages SET status='missing' WHERE status='retrying'")
        cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=_RETENTION_DAYS)).isoformat()
        conn.execute("DELETE FROM discord_messages WHERE updated_at < ?", (cutoff,))
        conn.execute("DELETE FROM discord_recovery_scans WHERE COALESCE(completed_at, started_at) < ?", (cutoff,))
        conn.execute("DELETE FROM discord_recovery_cursors WHERE updated_at < ?", (cutoff,))

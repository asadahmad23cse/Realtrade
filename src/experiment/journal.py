"""
Append-only record of what was known and predicted, and when.

Each row stores a hash of the row before it, so a changed, removed or reordered
row breaks the chain. Removing the newest rows can only be noticed by comparing
with a hash saved elsewhere, which is why the daily command also writes the
latest hash to a file that is committed to Git.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

START = "0" * 64


class JournalError(RuntimeError):
    """The journal refused a write, or its history does not check out."""


def _hash(at: str, kind: str, key: str, payload: str, previous: str) -> str:
    return hashlib.sha256(json.dumps([at, kind, key, payload, previous]).encode()).hexdigest()


class Journal:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS journal (
                    seq INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
                    payload TEXT NOT NULL, previous TEXT NOT NULL, hash TEXT NOT NULL, UNIQUE (kind, key));
                CREATE TRIGGER IF NOT EXISTS no_update BEFORE UPDATE ON journal
                    BEGIN SELECT RAISE(ABORT, 'the journal is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS no_delete BEFORE DELETE ON journal
                    BEGIN SELECT RAISE(ABORT, 'the journal is append-only'); END;
            """)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, isolation_level=None, timeout=30)

    def add(self, kind: str, key: str, payload: dict, now: datetime) -> bool:
        """
        Write one row. Returns False if the identical row exists already.

        A different payload for an existing key is an error: first versions are final.
        """
        if now.tzinfo is None:
            raise JournalError("Times must include a time zone")
        at = now.astimezone(timezone.utc).isoformat(timespec="seconds")
        text = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                old = db.execute("SELECT payload FROM journal WHERE kind = ? AND key = ?", (kind, key)).fetchone()
                if old:
                    db.execute("ROLLBACK")
                    if old[0] == text:
                        return False
                    raise JournalError(f"{kind} {key} is already recorded and cannot be changed")
                last = db.execute("SELECT at, hash FROM journal ORDER BY seq DESC LIMIT 1").fetchone()
                if last and at < last[0]:
                    raise JournalError(f"The clock went backwards: {at} is before the last entry, {last[0]}")
                previous = last[1] if last else START
                db.execute(
                    "INSERT INTO journal (at, kind, key, payload, previous, hash) VALUES (?, ?, ?, ?, ?, ?)",
                    (at, kind, key, text, previous, _hash(at, kind, key, text, previous)),
                )
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        return True

    def read(self, kind: str) -> dict[str, dict]:
        """All rows of one kind by key, oldest first. The write time is added as `_at`."""
        with closing(self._connect()) as db:
            rows = db.execute("SELECT key, at, payload FROM journal WHERE kind = ? ORDER BY seq", (kind,)).fetchall()
        return {key: {**json.loads(payload), "_at": datetime.fromisoformat(at)} for key, at, payload in rows}

    def verify(self) -> tuple[int, str]:
        """Recompute every hash. Returns the number of rows and the latest hash."""
        previous, count = START, 0
        with closing(self._connect()) as db:
            for seq, at, kind, key, payload, stored_previous, stored in db.execute(
                "SELECT seq, at, kind, key, payload, previous, hash FROM journal ORDER BY seq"
            ):
                if stored_previous != previous or stored != _hash(at, kind, key, payload, previous):
                    raise JournalError(f"Entry {seq} ({kind} {key}) was altered or an earlier one is missing")
                previous, count = stored, count + 1
        return count, previous

    def contains_hash(self, value: str) -> bool:
        with closing(self._connect()) as db:
            return value == START or db.execute("SELECT 1 FROM journal WHERE hash = ?", (value,)).fetchone() is not None

"""
The permanent record of signals. It uses the experiment's append-only journal format in a file of its own.

Nothing is ever edited: a signal, its entry and its exit are separate rows, each written once. An altered row breaks
the chain of hashes. Removing the newest rows can't be noticed from the file alone, so keep a copy.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from src.desk.continuity import examine, read_rows
from src.experiment.journal import Journal, JournalError

PATH = Path("data/signal_ledger.db")
FOLDER = Path("~/TradeVexBackups")
KINDS = ("account", "rules", "scan", "signal", "entry", "close_request", "exit", "review", "recovery", "assessment", "brief",
         "method", "code", "check", "day_check")  # how results are judged, each rule's fingerprint, and the checks against NSE's files


def folders(config: dict | None, path: Path) -> list[Path]:
    """Where a record's copies are. A record in another place keeps its own, so a rehearsal never touches the real ones."""
    given = ((config or {}).get("signals") or {}).get("backup_folders")
    return [Path(f) for f in given] if given else [FOLDER if Path(path) == PATH else Path(path).parent / "copies"]


class Ledger:
    def __init__(self, path: Path = PATH):
        self.path = Path(path)
        self._kept: tuple | None = None
        self._last: tuple[int, str] | None = None  # the newest row this process has seen

    @property
    def name(self) -> str:
        return str(self.path.resolve())

    def add(self, kind: str, key: str, payload: dict, now: datetime) -> bool:
        if kind not in KINDS:
            raise ValueError(f"Unknown kind of record: {kind}")
        if not self.path.exists():  # writing would silently begin a new record
            raise JournalError("The signal record is missing")
        self._same()
        done = Journal(self.path).add(kind, key, payload, now)
        self._last = self._newest()
        return done

    def _ask(self, text: str, *values) -> tuple | None:
        try:
            with closing(sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as db:
                return db.execute(text, values).fetchone()
        except sqlite3.Error as error:
            raise JournalError(f"The signal record can't be read ({error})") from None

    def _newest(self) -> tuple[int, str] | None:
        return self._ask("SELECT seq, hash FROM journal ORDER BY seq DESC LIMIT 1")

    def _same(self) -> None:
        """The file must still hold the newest row that this process saw in it."""
        if self._last and (self._ask("SELECT hash FROM journal WHERE seq = ?", self._last[0]) or (None,))[0] != self._last[1]:
            raise JournalError("The signal record was replaced while TradeVex was running")

    def forget(self) -> None:
        """Read everything anew. Only after the whole file was compared with its copies."""
        self._kept = self._last = None

    def _count(self) -> int:
        return self._ask("SELECT COALESCE(MAX(seq), 0) FROM journal")[0]

    def read(self) -> dict[str, dict[str, dict]]:
        """Every record by kind and key. The chain is checked whenever something new was written."""
        if not self.path.exists():
            return {kind: {} for kind in KINDS}
        count = self._count()
        if not self._kept or self._kept[0] != count:
            found, rows = {kind: {} for kind in KINDS}, read_rows(self.path)
            for _, at, kind, key, payload, _, _ in rows:
                found.setdefault(kind, {})[key] = {**json.loads(payload), "_at": datetime.fromisoformat(at)}
            self._kept = (count, found)
            self._last = (rows[-1][0], rows[-1][6]) if rows else None
        return self._kept[1]

    def integrity(self) -> dict:
        if not self.path.exists():
            return {"state": "empty", "records": 0, "text": "No records yet"}
        try:
            seen = examine(self.path)
        except JournalError as error:
            return {"state": "problem", "records": None, "text": str(error)}
        return {"state": "ok", "records": seen.rows, "text": "Unaltered", "fingerprint": seen.head[:12]}

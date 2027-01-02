"""
The permanent record of signals. It uses the experiment's append-only journal format in a file of its own.

Nothing is ever edited: a signal, its entry and its exit are separate rows, each written once. An altered row breaks
the chain of hashes. Removing the newest rows can't be noticed from the file alone, so keep a copy.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from src.experiment.journal import Journal, JournalError

PATH = Path("data/signal_ledger.db")
KINDS = ("account", "rules", "scan", "signal", "entry", "close_request", "exit", "review", "assessment", "brief",
         "method", "code", "check", "day_check")  # how results are judged, each rule's fingerprint, and the checks against NSE's files


class Ledger:
    def __init__(self, path: Path = PATH):
        self.path = Path(path)
        self._kept: tuple | None = None

    def add(self, kind: str, key: str, payload: dict, now: datetime) -> bool:
        if kind not in KINDS:
            raise ValueError(f"Unknown kind of record: {kind}")
        return Journal(self.path).add(kind, key, payload, now)

    def _count(self) -> int:
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            return db.execute("SELECT COALESCE(MAX(seq), 0) FROM journal").fetchone()[0]

    def read(self) -> dict[str, dict[str, dict]]:
        """Every record by kind and key. The chain is checked whenever something new was written."""
        if not self.path.exists():
            return {kind: {} for kind in KINDS}
        count = self._count()
        if not self._kept or self._kept[0] != count:
            journal = Journal(self.path)
            journal.verify()
            self._kept = (count, {kind: journal.read(kind) for kind in KINDS})
        return self._kept[1]

    def integrity(self) -> dict:
        if not self.path.exists():
            return {"state": "empty", "records": 0, "text": "No records yet"}
        try:
            count, head = Journal(self.path).verify()
        except JournalError as error:
            return {"state": "problem", "records": None, "text": str(error)}
        return {"state": "ok", "records": count, "text": "Unaltered", "fingerprint": head[:12]}

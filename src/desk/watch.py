"""
Looks after the signal desk when nobody is watching: copies the record and tells the person about problems.

- A copy is made whenever the record has grown, checked before it gets its name, and never overwritten or deleted.
- A record that no longer holds what an earlier copy held was shortened or replaced. That is an alert, and no copy is made.
- Alerts are Windows notifications on this computer. Nothing is sent anywhere.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from src.experiment.journal import Journal, JournalError

logger = logging.getLogger(__name__)
FOLDER = "~/TradeVexBackups"
PATIENCE = timedelta(hours=2)  # late prices are normal in the evening, so a failing scan is told only after this
AGAIN = timedelta(hours=24)


def notify(title: str, text: str) -> None:
    from plyer import notification  # type: ignore[import]

    notification.notify(title=title[:60], message=text[:240], app_name="TradeVex", timeout=10)


def back_up(source: Path, folder: Path) -> Path | None:
    """Copy the record if it has grown. Returns the new copy, or None when the newest one is still current."""
    source, folder = Path(source), Path(folder).expanduser()
    if not source.exists():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    live, copies = Journal(source), sorted(folder.glob("signal_ledger_rows_*.db"))
    count, head = live.verify()
    if copies:
        kept, kept_head = Journal(copies[-1]).verify()
        if not live.contains_hash(kept_head):
            raise JournalError(f"The signal record no longer holds the {kept} rows of the copy {copies[-1].name}")
        if kept >= count:
            return None
    part = folder / "signal_ledger_unchecked.part"
    part.unlink(missing_ok=True)
    with closing(sqlite3.connect(source, timeout=30)) as old, closing(sqlite3.connect(part)) as new:
        old.backup(new)
    found, found_head = Journal(part).verify()  # the record may have grown since the count
    if found < count or not live.contains_hash(found_head):
        raise JournalError("The new copy of the signal record is incomplete")
    done = folder / f"signal_ledger_rows_{found:08d}.db"
    part.replace(done)
    return done


class Watch:
    def __init__(self, desk, tell=notify):
        self.desk, self.tell = desk, tell
        self._told: dict[str, datetime] = {}
        self._since: datetime | None = None

    @property
    def folders(self) -> list[str]:
        return (self.desk.config.get("signals") or {}).get("backup_folders") or [FOLDER]

    def look(self) -> None:
        """After every run of the desk. Nothing here may stop the desk."""
        now, problems = self.desk.now(), []
        for folder in self.folders:
            try:
                back_up(self.desk.ledger.path, Path(folder))
            except (OSError, sqlite3.Error, JournalError) as error:
                problems.append(f"{folder}: {error}")
        self.desk.state["backup_problem"] = "; ".join(problems) or None
        self._since = (self._since or now) if self.desk.state["problem"] else None
        for alert in self.desk.alerts():
            late = alert["text"] == self.desk.LATE and now - self._since < PATIENCE
            if late or now - self._told.get(alert["text"], now - AGAIN) < AGAIN:
                continue
            self._told[alert["text"]] = now
            try:
                self.tell(f"TradeVex: {alert['text']}", alert["detail"])
            except Exception as error:  # a missing notification must not stop the desk
                logger.warning("The alert wasn't shown (%s): %s", type(error).__name__, alert["text"])

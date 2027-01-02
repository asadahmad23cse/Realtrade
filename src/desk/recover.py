"""
What a person does when paper trading stopped because the record is missing, damaged, shortened or replaced.

    .venv\\Scripts\\python.exe -m src.desk.recover status
    .venv\\Scripts\\python.exe -m src.desk.recover restore --copy NAME --confirm FINGERPRINT "what happened"
    .venv\\Scripts\\python.exe -m src.desk.recover adopt --confirm FINGERPRINT "why this record is the right one"
    .venv\\Scripts\\python.exe -m src.desk.recover new "why a new record begins"

- restore puts a checked copy in place. The file it replaces is kept beside the copies.
- adopt goes on with the record as it is, although copies are missing or hold other rows.
- new begins an empty record. It is refused while any checked copy exists.

The fingerprint is shown by status, so nobody confirms something they haven't seen. Each step becomes a row of the record.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

import yaml  # type: ignore[import]

from src.desk.alone import claim, release
from src.desk.continuity import Continuity, Report, back_up, examine, finish_crash, fresh
from src.desk.ledger import Ledger, folders
from src.experiment.journal import Journal, JournalError
from src.risk.india_charges import IST

SHOWN = 12


class Recovery:
    def __init__(self, ledger: Ledger, places: list[Path], now: datetime):
        self.ledger, self.now = ledger, now
        self.places = [Path(p).expanduser() for p in places]
        self.continuity = Continuity(ledger.path, self.places)

    def _alone(self) -> None:
        if not claim(self.ledger.name):
            raise JournalError("TradeVex is writing this record. It can only be recovered while trading is stopped")
        finish_crash(self.ledger.path)

    def _note(self, what: str, reason: str, supersedes: list, **more) -> None:
        if len(reason.strip()) < 15:
            raise JournalError("Write down what happened, in at least 15 characters")
        Journal(self.ledger.path).add("recovery", f"{what}:{self.now.isoformat(timespec='seconds')}", {"what": what, "reason": reason.strip()[:500], "supersedes": supersedes, **more}, self.now)
        for place in self.places:
            back_up(self.ledger.path, place)

    @staticmethod
    def _others(report: Report, head: str, hashes: set[str]) -> list[str]:
        """Copies that don't belong to the chosen history. They stay on disk but no longer stop trading."""
        return [h for _, _, h in (*report.good, *report.conflicts) if h not in hashes and h != head] + [f.name for f in report.damaged]

    def begin(self, reason: str) -> None:
        self._alone()
        report = self.continuity.check()
        if report.good or report.conflicts:
            raise JournalError("Checked copies of an earlier record exist. Use restore")
        if self.ledger.path.exists():
            raise JournalError("A record exists. Move it away yourself if it is worthless, or use adopt")
        if len(reason.strip()) < 15:
            raise JournalError("Write down why, in at least 15 characters")
        self._note("new", reason, [f.name for f in report.damaged])

    def adopt(self, confirm: str, reason: str) -> None:
        self._alone()
        report = self.continuity.check()
        if report.live is None or not report.live.rows:
            raise JournalError(report.problem or "There is no record")
        if confirm != report.live.head[:SHOWN]:
            raise JournalError("The fingerprint isn't the record's. Run status first")
        self._note("adopt", reason, self._others(report, report.live.head, report.live.hashes), rows=report.live.rows)

    def restore(self, name: str, confirm: str, reason: str) -> Path | None:
        """Returns where the replaced file went."""
        self._alone()
        if len(reason.strip()) < 15:
            raise JournalError("Write down what happened, in at least 15 characters")
        report = self.continuity.check()
        chosen = next((f for f, _, _ in (*report.good, *report.conflicts) if f.name == name), None)
        if chosen is None:
            raise JournalError(f"{name} isn't a checked copy")
        seen = examine(chosen)
        if confirm != seen.head[:SHOWN]:
            raise JournalError("The fingerprint isn't that copy's. Run status first")
        path, aside = self.ledger.path, None
        part = path.with_suffix(".restoring")
        fresh(part)
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(f"{chosen.resolve().as_uri()}?mode=ro", uri=True)) as old, closing(sqlite3.connect(part)) as new:
            old.backup(new)
        if examine(part).head != seen.head:
            raise JournalError("The copy couldn't be written completely. Nothing was changed")
        if path.exists():
            aside = chosen.parent / f"set_aside_{self.now:%Y-%m-%d_%H%M%S}.db"
            if aside.exists():
                raise JournalError(f"{aside.name} exists already")
            aside.write_bytes(path.read_bytes())
            if aside.read_bytes() != path.read_bytes():
                raise JournalError("The replaced file couldn't be kept. Nothing was changed")
        Path(f"{path}-journal").unlink(missing_ok=True)  # it belongs to the replaced file
        part.replace(path)
        self._note("restore", reason, self._others(report, seen.head, seen.hashes), copy=name, rows=seen.rows, set_aside=aside.name if aside else None)
        return aside


def describe(report: Report) -> str:
    lines = [f"Trading is stopped: {report.problem}" if report.problem else "The record is complete. Nothing to recover."]
    lines.append(f"Record: {report.live.rows} rows, fingerprint {report.live.head[:SHOWN]}" if report.live else "Record: missing or unreadable")
    lines += [f"Copy: {f.name}, {rows} rows, fingerprint {head[:SHOWN]}" + (", holds rows the record lacks" if (f, rows, head) in report.conflicts else "")
              for f, rows, head in sorted((*report.good, *report.conflicts), key=lambda c: -c[1])[:10]]
    return "\n".join(lines + [f"Note: {w}" for w in report.warnings])


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.desk.recover", description="Recover the paper record after trading stopped")
    parser.add_argument("--config", default="config.yaml")
    todo = parser.add_subparsers(dest="what", required=True)
    todo.add_parser("status")
    for what in ("restore", "adopt", "new"):
        one = todo.add_parser(what)
        if what == "restore":
            one.add_argument("--copy", required=True)
        if what != "new":
            one.add_argument("--confirm", required=True)
        one.add_argument("reason")
    given = parser.parse_args(arguments)
    config = yaml.safe_load(Path(given.config).read_text(encoding="utf-8")) or {}
    ledger = Ledger()
    work = Recovery(ledger, folders(config, ledger.path), datetime.now(IST))
    try:
        if given.what == "new":
            work.begin(given.reason)
        elif given.what == "adopt":
            work.adopt(given.confirm, given.reason)
        elif given.what == "restore":
            work.restore(given.copy, given.confirm, given.reason)
        print(describe(work.continuity.check()))
    except (JournalError, OSError, sqlite3.Error) as error:
        print(f"Not done: {error}", file=sys.stderr)
        return 1
    finally:
        release(ledger.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""
Is the signal record still the one it was? Checked before every scan and every own trade.

The record proves that no row was changed, but not that it is complete: a deleted or replaced file looks like a new
account. So it must hold everything its checked copies hold. If it doesn't, or if there is nothing to compare it with,
nothing is written until a person has dealt with it (src/desk/recover.py). Nothing here deletes or overwrites a copy.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from src.experiment.journal import START, JournalError, _hash

NAME = "signal_ledger_rows_*.db"
HELP = "See what happened with: python -m src.desk.recover status"


@dataclass
class Seen:
    """A record file that was read and whose every hash is right."""
    rows: int
    head: str
    hashes: set[str]
    superseded: set[str]  # heads and names of copies that a person set aside during a recovery


@dataclass
class Report:
    problem: str | None = None
    warnings: list[str] = field(default_factory=list)
    live: Seen | None = None
    good: list[tuple[Path, int, str]] = field(default_factory=list)    # checked copies: file, rows, latest hash
    conflicts: list[tuple[Path, int, str]] = field(default_factory=list)  # checked copies that hold rows the record lacks
    damaged: list[Path] = field(default_factory=list)


def finish_crash(path: Path) -> None:
    """Let SQLite undo a write that a crash cut off. It only does so in a file opened for writing. Call it as the only writer."""
    if Path(path).exists() and Path(f"{path}-journal").exists():
        try:
            with closing(sqlite3.connect(path, timeout=30)) as db:
                db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.Error:
            pass  # the check that follows says what is wrong


def fresh(part: Path) -> Path:
    """Remove what an interrupted copy left, with its repair file, which would otherwise spoil the next one."""
    for file in (part, Path(f"{part}-journal")):
        file.unlink(missing_ok=True)
    return part


def read_rows(path: Path) -> list[tuple]:
    """Every row (seq, at, kind, key, payload, previous, hash), after checking each hash. Never changes the file: opening it in the usual way repairs an empty or altered one."""
    try:
        with closing(sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as db:
            rows = db.execute("SELECT seq, at, kind, key, payload, previous, hash FROM journal ORDER BY seq").fetchall()
    except sqlite3.Error as error:
        raise JournalError(f"{Path(path).name} can't be read ({error})") from None
    previous = START
    for seq, at, kind, key, payload, stored_previous, stored in rows:
        if stored_previous != previous or stored != _hash(at, kind, key, payload, previous):
            raise JournalError(f"{Path(path).name}: entry {seq} ({kind} {key}) was altered or an earlier one is missing")
        previous = stored
    return rows


def examine(path: Path) -> Seen:
    rows = read_rows(path)
    superseded = {name for row in rows if row[2] == "recovery" for name in json.loads(row[4])["supersedes"]}
    return Seen(len(rows), rows[-1][6] if rows else START, {row[6] for row in rows}, superseded)


def rows_named(path: Path) -> int:
    """How many rows a copy should have, by its name."""
    part = path.stem.removeprefix("signal_ledger_rows_").split("_")[0]
    return int(part) if part.isdigit() else 0


class Continuity:
    def __init__(self, path: Path, folders: list[Path]):
        self.path, self.folders = Path(path), [Path(f).expanduser() for f in folders]
        self._known: dict[tuple, tuple[int, str] | None] = {}

    def _copy(self, file: Path) -> tuple[int, str] | None:
        """Rows and latest hash of a copy, or None if it is damaged. An unchanged file is read once."""
        try:
            stat = file.stat()
            key = (str(file), stat.st_size, stat.st_mtime_ns)
            if key not in self._known:
                seen = examine(file)
                self._known[key] = (seen.rows, seen.head) if seen.rows else None
            return self._known[key]
        except OSError:
            return None
        except JournalError:
            self._known[key] = None
            return None

    def check(self) -> Report:
        out, found = Report(), []
        for folder in self.folders:
            try:
                if not folder.is_dir():
                    out.warnings.append(f"The backup folder {folder} isn't there")
                    continue
                found += [(file, self._copy(file)) for file in sorted(folder.glob(NAME))]
            except OSError as error:
                out.warnings.append(f"The backup folder {folder} can't be read ({type(error).__name__})")
        try:
            out.live = examine(self.path) if self.path.exists() else None
        except (JournalError, OSError) as error:
            out.problem = f"The signal record is damaged: {error}"
        live = out.live
        for file, copy in found:
            if live and (file.name in live.superseded or copy and copy[1] in live.superseded):
                continue
            if copy is None:
                out.damaged.append(file)
            elif live and copy[1] not in live.hashes:
                out.conflicts.append((file, *copy))
            else:
                out.good.append((file, *copy))
        out.warnings += [f"The copy {file.name} is damaged" for file in out.damaged]
        if out.problem:
            return out
        if live is None:
            out.problem = "The signal record is missing" + (f", but a checked copy with {max(c[1] for c in out.good)} rows exists" if out.good else ", and no checked copy was found")
        elif not live.rows:
            out.problem = "The signal record is empty"
        elif out.conflicts:
            file, rows, _ = max(out.conflicts, key=lambda c: c[1])
            out.problem = f"The signal record has {live.rows} rows but lacks some that the copy {file.name} holds ({rows} rows). It was shortened or replaced"
        elif longer := [f for f in out.damaged if rows_named(f) > live.rows]:
            out.problem = f"The signal record has only {live.rows} rows, while the damaged copy {longer[-1].name} had more"
        elif not out.good:
            out.problem = "There is no checked copy to compare the signal record with"
        return out


def back_up(source: Path, folder: Path) -> Path | None:
    """Copy the record if it has grown. The copy gets its name only after it was checked. Returns it, or None if the newest copy is current."""
    source, folder = Path(source), Path(folder).expanduser()
    if not source.exists():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    report = Continuity(source, [folder]).check()
    if report.live is None or report.conflicts:
        raise JournalError(report.problem or "The signal record can't be copied")
    if any(rows >= report.live.rows for _, rows, _ in report.good):
        return None
    part = fresh(folder / "signal_ledger_unchecked.part")
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as old, closing(sqlite3.connect(part)) as new:
        old.backup(new)
    copied = examine(part)
    if report.live.head not in copied.hashes:  # it may have grown since, never shrunk
        raise JournalError("The new copy of the signal record is incomplete")
    name = f"signal_ledger_rows_{copied.rows:08d}_{copied.head[:8]}"
    done, n = folder / f"{name}.db", 1
    while done.exists():  # a damaged copy of the same rows is kept too
        n += 1
        done = folder / f"{name}_{n}.db"
    part.rename(done)
    return done

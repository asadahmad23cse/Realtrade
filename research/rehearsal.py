"""
Practise two quarters of the results experiment on invented data, through the real commands.

    python research/rehearsal.py

Runs register, universe, events, scores, picks, daily, resolve and report exactly as typed by a person,
with a pretend clock and a pretend Upstox. It works in a temporary folder that is deleted afterwards:
the real journal, .env, Upstox and NSE are never touched. Every trade is then checked against a separate
calculation. Passing shows that the machinery works. It says nothing about profit. Takes two to three minutes.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import shutil
import sqlite3
import sys
import tempfile
from bisect import bisect_left, bisect_right
from contextlib import closing, redirect_stdout
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from research import results_drift as app
from research.upstox_check import ReadOnlySession
from src.dashboard.experiment_status import status
from src.experiment import results_drift as drift
from src.experiment.journal import Journal, JournalError
from src.experiment.nse_calendar import CALENDAR
from src.experiment.results_drift import DESIGN
from src.experiment.upstox_prices import INSTRUMENTS, MARKET_INDEX, Upstox
from src.risk.india_charges import IST

COMPANIES = 60
SMALL = {"universe_size": COMPANIES, "covered_companies": 10, "minimum_strong": 5, "minimum_others": 20, "minimum_strong_weeks": 3, "resamples": 1000}
FIRST, SECOND = "2026-12-31", "2027-03-31"
LAST_DAY = date(2027, 7, 9)
SPLIT, SECRET_SPLIT, DIVIDEND, SHORT_FEED, MISSED = "S3", "S5", "S7", "S9", "S11"


class Market:
    """Invented prices, results and corporate actions, and the answers Upstox would give about them."""

    def __init__(self, seed: int = 11):
        rng = np.random.default_rng(seed)
        days = pd.bdate_range("2025-11-03", LAST_DAY)
        self.days = days[[not CALENDAR.covers(d.date()) or CALENDAR.is_session(d.date()) for d in days]]
        self.names = [f"S{i}" for i in range(COMPANIES + 1)]  # the last one replaces S0 in the second quarter
        moves = rng.normal(0, 0.010, (len(self.days), len(self.names))) + rng.normal(0, 0.006, (len(self.days), 1))
        self.results: list[dict] = []
        for period, first, last in ((FIRST, date(2027, 1, 12), date(2027, 2, 16)), (SECOND, date(2027, 4, 12), date(2027, 5, 20))):
            possible = [d for d in self.days if first <= d.date() <= last]
            for column in range(COMPANIES) if period == FIRST else range(1, COMPANIES + 1):
                day, midday = possible[rng.integers(len(possible))], column % 4 == 1
                if period == FIRST and column == COMPANIES - 1:
                    day = pd.Timestamp("2027-03-12")  # so late that its trade is still open when the next quarter starts
                at = time(13, 0, 20) if midday else time(18, int(rng.integers(60)))
                moves[self.days.get_loc(day) + (0 if midday else 1), column] += rng.normal(0, 0.06)
                self.results.append({"symbol": self.names[column], "period": period, "at": datetime.combine(day.date(), at, IST), "exact": midday})
        self.close = pd.DataFrame(200 * np.exp(np.cumsum(moves, axis=0)), index=self.days, columns=self.names)
        self.open = self.close.shift(1).bfill()
        self.volume = pd.Series([1e5 if n != self.names[-1] else 1e3 for n in self.names], index=self.names)
        self.actions: dict[str, list] = {}
        for name, kind in ((SPLIT, "listed"), (SECRET_SPLIT, "unlisted"), (DIVIDEND, "dividend")):
            at = self.days.get_loc(pd.Timestamp(self.result(name, FIRST)["at"].date())) + 8
            ex = self.days[at]
            self.actions[name] = [ex, kind]
            if kind != "dividend":
                for frame in (self.open, self.close):
                    frame.loc[ex:, name] /= 2
        self.dates = [str(d.date()) for d in self.days]
        self.rows = {n: [[f"{d}T00:00:00+05:30", o, max(o, c), min(o, c), c, float(self.volume[n]), 0]
                         for d, o, c in zip(self.dates, self.open[n].tolist(), self.close[n].tolist())] for n in self.names}
        self.faults: list[str] = []
        self.now = datetime(2027, 1, 4, 7, 30, tzinfo=IST)

    def result(self, name: str, period: str) -> dict:
        return next(r for r in self.results if r["symbol"] == name and r["period"] == period)

    def get(self, url: str, **_):
        """Answer one request in Upstox's documented shape."""
        if self.faults:
            return Answer(int(self.faults.pop(0)), {"status": "error"})
        if url == INSTRUMENTS:
            second = self.now.date() > date.fromisoformat(SECOND)
            rows = [{"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": n, "instrument_key": f"NSE_EQ|INE{n}", "isin": f"INE{n}"}
                    for n in (self.names[1:] if second else self.names[:-1])]
            return Answer(200, content=gzip.compress(json.dumps(rows).encode()))
        parts = unquote(urlsplit(url).path).split("/")
        if "corporate-actions" in parts:
            return Answer(200, {"status": "success", "data": self._actions(parts[-2].removeprefix("INE"))})
        key, unit, _, end, start = parts[3:]
        rows = self._minutes(key, start) if unit == "minutes" else self._days(key.removeprefix("NSE_EQ|INE"), start, end)
        return Answer(200, {"status": "success", "data": {"candles": rows}})

    def _actions(self, name: str) -> list[dict]:
        if name not in self.actions or self.actions[name][1] == "unlisted":
            return []
        ex, kind = self.actions[name]
        text = ex.strftime("%d %b %Y")
        return [{"name": "Dividend", "expiry_date": text, "amount": 4.0, "ratio": None} if kind == "dividend"
                else {"name": "Bonus", "expiry_date": text, "amount": None, "ratio": "1:1"}]

    def _days(self, name: str, start: str, end: str) -> list[list]:
        end = min(end, (self.now.date() - timedelta(days=1)).isoformat())
        first, last = bisect_left(self.dates, start), bisect_right(self.dates, end)
        return self.rows[name][first:last][::-1]

    def _minutes(self, key: str, day: str) -> list[list]:
        times = pd.date_range(f"{day} 09:15", periods=375, freq="1min", tz=IST)
        if key == MARKET_INDEX:
            values = 20_000 + np.arange(375) % 7
        else:
            name = key.removeprefix("NSE_EQ|INE")
            values = np.where(times < pd.Timestamp(f"{day} 13:01", tz=IST), self.open.loc[day, name], self.close.loc[day, name])
            if name == SHORT_FEED:
                times, values = times[:-90], values[:-90]
        return [[t.isoformat(), float(v), float(v), float(v), float(v), 0 if key == MARKET_INDEX else 50, 0] for t, v in zip(times, values)][::-1]


class Answer:
    def __init__(self, code: int, body: dict | None = None, content: bytes = b""):
        self.status_code, self._body, self.content = code, body, content

    def json(self) -> dict:
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code != 200:
            raise OSError(f"HTTP {self.status_code}")


class Rehearsal:
    def __init__(self, folder: Path):
        self.folder, self.market, self.checks = folder, Market(), []
        self.session = ReadOnlySession(self.market)
        market = self.market

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return market.now.astimezone(tz)

        self.patches = [
            patch.dict(DESIGN, SMALL), patch.object(app, "JOURNAL", folder / "journal.db"), patch.object(app, "HEADS", folder / "heads.txt"),
            patch.object(app, "datetime", Clock), patch.object(app, "Upstox", lambda: Upstox(self.session, sleep=lambda s: None)),
            patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": "rehearsal"}), patch("dotenv.load_dotenv"),
        ]

    def check(self, name: str, passed: bool) -> None:
        self.checks.append((name, bool(passed)))

    def command(self, *words: str):
        """Type one command. Returns what it printed, or the error that stopped it."""
        out = io.StringIO()
        try:
            with patch.object(sys, "argv", ["results_drift.py", *words]), redirect_stdout(out):
                app.main()
        except (JournalError, ValueError, RuntimeError, OSError) as error:
            return f"Stopped: {error}"
        text = out.getvalue()
        return json.loads(text[text.index("{"):]) if "{" in text else text.strip()

    def at(self, day: date, hour: int, minute: int = 0) -> None:
        self.market.now = datetime.combine(day, time(hour, minute), IST)

    def evening(self, day: date) -> None:
        rows = [r for r in self.market.results if r["at"].date() == day]
        if not rows:
            return
        self.at(day, 20)
        path = self.folder / "results.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["symbol", "period", "published_at", "source", "link", "time_source"])
            for r in rows:
                writer.writerow([r["symbol"], r["period"], r["at"].isoformat(timespec="seconds" if r["exact"] else "minutes"), "rehearsal", "", "exchange"])
        if self.command("events", str(path)) != {"refused": {}}:
            self.check(f"results of {day} are accepted", False)
        ids = [drift.event_id(r["period"], r["symbol"]) for r in rows]
        evidence = [{"text": "Invented", "source": "rehearsal", "published_at": self.market.now.isoformat()}]
        files = {
            "scores": [{"event_id": key, "score": 1 + number % 5, "evidence": evidence, "contradicting": [], "missing": [], "invalidation": "none",
                        "model": "rehearsal", "prompt_version": "1"} for number, key in enumerate(ids)],
            "picks": [{"event_id": key, "reason": "rehearsal", "model": "rehearsal"} for key in ids[:1]]}
        for kind, rows in files.items():
            path = self.folder / f"{kind}.json"
            path.write_text(json.dumps(rows), encoding="utf-8")
            if self.command(kind, str(path)) != {"refused": {}}:
                self.check(f"{kind} of {day} are accepted", False)

    def run(self) -> list[tuple[str, bool]]:
        for item in self.patches:
            item.start()
        try:
            self._run()
        finally:
            for item in reversed(self.patches):
                item.stop()
        return self.checks

    def _run(self) -> None:
        market, missed = self.market, self.market.result(MISSED, FIRST)
        self.check("nothing runs before registration", "isn't registered" in str(self.command("daily")))
        self.check("registration is recorded once", self.command("register") == "registered" and self.command("register") == "already registered")
        self.at(date(2027, 1, 5), 8)
        self.check("first company list is fixed", self.command("universe", FIRST) == f"{COMPANIES} companies fixed for {FIRST}")
        skipped = CALENDAR.session_after(drift.reaction_day(missed["at"]))
        refused_token = retried = False
        for stamp in market.days[market.days >= "2027-01-06"]:
            day = stamp.date()
            self.at(day, 8, 15)
            if day == date(2027, 4, 2):
                self.check("second company list is fixed while old trades are open",
                           self.command("universe", SECOND) == f"{COMPANIES} companies fixed for {SECOND}" and any(app.waiting(Journal(app.JOURNAL))))
            if day != skipped and any(app.waiting(Journal(app.JOURNAL))):
                if not refused_token:
                    market.faults, refused_token = ["401"], True
                    self.check("a refused token stops the run safely", "token" in str(self.command("daily")))
                    market.faults, retried = ["429", "503"], True
                answer = self.command("daily")
                if not isinstance(answer, dict):
                    self.check(f"daily run of {day}: {answer}", False)
            self.evening(day)
        self.check("busy-server answers are retried", retried and not market.faults)
        self._finish(missed)

    def _finish(self, missed: dict) -> None:
        market, journal = self.market, Journal(app.JOURNAL)
        secret = drift.event_id(FIRST, SECRET_SPLIT)
        report = self.command("report")
        self.check("an unexplained 50% fall waits for a person", report["seasons"][FIRST]["needs_review"] == [secret] and report["finished"] == 0)
        ex = market.actions[SECRET_SPLIT][0].date().isoformat()
        self.check("the person's answer is recorded", self.command("resolve", secret, "2", ex, "rehearsal notice") == "recorded")
        report = self.command("report")
        decisions, outcomes = journal.read("decision"), app.resolved_outcomes(journal)
        self.check("both quarters finish and count", report["finished"] == 2 and report["counted"] == 2)
        self.check("the two-season decision is recorded without figures", list(report["decisions"]) == ["2"] and "advantage" not in json.dumps(report))
        self.check("every result was scored by the invented analyst", sorted(journal.read("score")) == sorted(decisions))
        late = [k for k, d in decisions.items() if d["status"] == "late"]
        expected = [drift.event_id(r["period"], r["symbol"]) for r in market.results if drift.reaction_day(r["at"]) == drift.reaction_day(missed["at"])]
        self.check("a missed morning makes exactly those results late", sorted(late) == sorted(expected))
        self.check("a shortened minute feed is unknown", decisions[drift.event_id(FIRST, SHORT_FEED)].get("same_day_status") == "incomplete")
        midday = [d for d in decisions.values() if d.get("same_day_timing")]
        self.check("other market-hours results get a same-day reaction", len(midday) > 10 and all(d["reaction_same_day"] is not None for d in midday))
        self.check("every result was decided and every trade settled", len(decisions) == len(market.results) and not any(app.waiting(journal)))
        wrong = [k for k, d in decisions.items() if d["status"] == "ok" and abs(outcomes[k]["normal"]["gross"] - self._by_hand(d)) > 1e-9]
        self.check("every trade matches a separate calculation", not wrong and len(outcomes) == len(decisions) - len(late))
        page = status(app.JOURNAL, app.HEADS, market.now)
        self.check("the portal page shows the same counts", [s["recorded"] for s in page["seasons"]] == [s["events"] for s in report["seasons"].values()]
                   and page["state"] in ("running", "ended"))

        backup = self.folder / "backup.db"
        with closing(sqlite3.connect(app.JOURNAL)) as source, closing(sqlite3.connect(backup)) as target:
            source.backup(target)
        self.check("a restored backup passes the history check", app.check_history(Journal(backup), app.HEADS) == app.check_history(journal, app.HEADS))
        with closing(sqlite3.connect(backup, isolation_level=None)) as db:
            db.execute("DROP TRIGGER no_update")
            db.execute("UPDATE journal SET payload = replace(payload, 'rehearsal', 'changed') WHERE kind = 'event' AND seq % 2 = 0")
        try:
            app.check_history(Journal(backup), app.HEADS)
            found = False
        except JournalError:
            found = True
        self.check("an altered journal is detected", found)

    def _by_hand(self, decision: dict) -> float:
        """The trade's return from the invented prices alone, without the experiment's code."""
        market, name = self.market, decision["symbol"]
        entry = list(market.days.strftime("%Y-%m-%d")).index(decision["session"]) + 1
        bought, sold = market.open[name].iloc[entry], market.open[name].iloc[entry + 20]
        ex, kind = market.actions.get(name, (None, None))
        inside = ex is not None and market.days[entry] < ex <= market.days[entry + 20]
        if inside and kind == "dividend":
            return (sold + 4.0) / bought - 1
        return (sold * (2 if inside else 1)) / bought - 1


def main() -> int:
    folder = Path(tempfile.mkdtemp(prefix="tradevex-rehearsal-"))
    try:
        checks = Rehearsal(folder).run()
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    for name, passed in checks:
        print(f"{'PASS' if passed else 'FAIL'}  {name}")
    print("\nInvented data only. This shows that the steps work, not that the idea makes money.")
    return 0 if all(passed for _, passed in checks) else 1


if __name__ == "__main__":
    sys.exit(main())

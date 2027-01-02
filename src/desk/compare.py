"""
Collects Upstox's daily prices beside the present ones and compares them. Paper trading never reads these prices.

    python -m src.desk.compare           what was found so far; connects to nothing
    python -m src.desk.compare --fees    what the recorded paper trades would have cost at each broker

Upstox may replace Yahoo only after DAYS sessions in which at least SHARE of its evening opens, highs, lows and closes
each lie within CLOSE_ENOUGH of NSE's official ones. Paper trading uses all four. A price that only one of them has counts
as wrong. A session counts only if nearly all shares could be compared. A person must still look at each difference.
"""

from __future__ import annotations

import argparse
import logging
import math
import sqlite3
import sys
import threading
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from src.dashboard.terminal import clock
from src.dashboard.terminal.nse import RESTRICTED, NoData
from src.data.upstox_daily import EVENING, LATER, YAHOO, Bar, Reader, Store
from src.experiment.journal import JournalError
from src.experiment.results_drift import DESIGN
from src.experiment.upstox_prices import PriceError
from src.risk.india_charges import IST

logger = logging.getLogger(__name__)
DAYS, SHARE, CLOSE_ENOUGH = 10, 0.99, 0.001
WHOLE = 0.95     # an evening reading with fewer prices is tried again, because the service may not be ready
FEWEST = 400     # shares in a session that counts. About 500 are asked for
COVERED = 0.95   # part of them that NSE's file must have. Without it, a few matching prices would look like full agreement
MOST_MISSED = 2  # sessions that may be missing among the newest DAYS that count
TRIES = 8        # failed or thin readings a day, a quarter of an hour apart
LOOK_BACK = 20   # sessions read again at most after a long break
PRICES = ("open", "high", "low", "close")


class Comparison:
    """Runs in its own thread, so it can't delay or stop a scan."""

    def __init__(self, desk, store: Store | None = None, reader=None, tell=None):
        self.desk, self.store, self._make, self.tell = desk, store or Store(), reader or Reader, tell
        self._reader, self._tried, self._told = None, {}, None
        self.state = {"problem": None}

    @property
    def wanted(self) -> bool:
        return (self.desk.config.get("prices") or {}).get("upstox") is True  # only an exact `true` connects

    def shares(self) -> dict[str, str | None]:
        """The shares the scan studies, and those held on paper, with NSE's ISIN."""
        table, book = self.desk.feed.table(), self.desk.ledger.read()
        studied = table[(table["turnover_rank"] <= DESIGN["universe_size"]) & ~table["series"].isin(RESTRICTED)]["symbol"]
        wanted = set(studied) | {s["symbol"] for s in book["signal"].values() if s["decision"] == "accepted" and self.desk._alive(s, book)}
        known = dict(zip(table["symbol"], table["isin"]))
        return {symbol: known.get(symbol) for symbol in sorted(wanted)}

    def look(self) -> str:
        """Read what is due. Never raises: a failure is kept in `state` and told once a day."""
        from src.desk.desk import due_session

        if not self.wanted:
            return "off"
        now = self.desk.now().astimezone(IST)
        due = due_session(now)
        try:
            done = self._work(now, due)
            self.state["problem"] = None
            return done
        except PermissionError as error:
            problem = str(error)
            self._tried[due] = TRIES  # the same token won't work in a quarter of an hour
        except (PriceError, NoData, JournalError, sqlite3.Error, OSError) as error:
            problem = f"{type(error).__name__}: {error}"
        except Exception as error:
            logger.exception("The Upstox comparison failed")
            problem = type(error).__name__
        self._reader = None  # a new token in .env needs a restart, a broken connection doesn't
        self.state["problem"] = problem
        logger.warning("Upstox comparison: %s", problem)
        if self.tell and self._told != now.date():
            self._told = now.date()
            try:
                self.tell("TradeVex: Upstox prices weren't read", f"{problem[:150]}. Paper trading isn't affected.")
            except Exception as error:  # a missing notification changes nothing
                logger.warning("The alert wasn't shown (%s)", type(error).__name__)
        return "failed"

    def _work(self, now: datetime, due: date) -> str:
        from src.desk.desk import next_session, opening

        evening, later = self.store.readings(EVENING), self.store.readings(LATER)
        self._keep_yahoo(now, evening)
        first = min(evening, default=due)
        sessions, day = [], first
        while day < due:
            sessions.append(day)
            day = next_session(day)
        old = [d for d in sessions[-LOOK_BACK:] if d not in later]
        new = due not in evening and now < opening(next_session(due))  # afterwards the quote is the next session's
        if not (old or new):
            return "up to date"
        if self._tried.get(due, 0) >= TRIES:
            return "given up for today"
        self._tried[due] = self._tried.get(due, 0) + 1
        self._reader = self._reader or self._make()
        isins = self.shares()
        shares = list(isins)
        keys, unmapped = self._reader.keys(isins)
        if not keys:
            raise PriceError("Upstox lists none of the studied shares")
        if new:
            bars, refused = self._reader.evening(keys, due)
            if not bars or (len(bars) < WHOLE * len(keys) and self._tried[due] < TRIES):  # nothing at all is a missed evening, not a measurement
                raise PriceError(f"Only {len(bars)} of {len(keys)} shares have a price for {due}. Most often: {Counter(refused.values()).most_common(1)[0][0]}")
            self.store.save(due, EVENING, shares, bars, now, unmapped | refused)
            self._keep_yahoo(now, {due: shares})
        if old:
            found = self._reader.later(keys, old[0], old[-1])
            for day in old:
                bars = {s: days[day] for s, days in found.items() if day in days}
                if not bars or (len(bars) < WHOLE * len(keys) and self._tried[due] < TRIES):
                    raise PriceError(f"Only {len(bars)} of {len(keys)} shares have a candle for {day}")
                self.store.save(day, LATER, shares, bars, now, unmapped)
        self._tried.pop(due, None)
        return "read"

    def _keep_yahoo(self, now: datetime, evening: dict[date, list[str]]) -> None:
        """What the scan itself used for the same day. Days that came from NSE's files have no Yahoo price."""
        panel, kept = self.desk.feed.loaded, self.store.readings(YAHOO)
        if panel is None:
            return
        for day, shares in evening.items():
            stamp = pd.Timestamp(day)
            if day in kept or stamp not in panel.days or (panel.nse_to and day <= panel.nse_to) or not panel.covered(day):
                continue
            rows = {name: panel.prices[name].loc[stamp] for name in (*PRICES, "volume")}
            bars = {s: Bar(*(float(rows[name].get(s, math.nan)) for name in (*PRICES, "volume")), stamp in panel.estimated) for s in shares}
            self.store.save(day, YAHOO, shares, {s: b for s, b in bars.items() if b.sound()}, now)

    def keep_running(self, every: int = 900) -> None:
        def work() -> None:
            while True:
                self.look()
                threading.Event().wait(every)
        threading.Thread(target=work, daemon=True, name="upstox-comparison").start()


def official(nse, days: list[date]) -> dict[date, dict[str, Bar]]:
    """NSE's own prices as printed on the day, from files already on this computer."""
    frame, out = nse.load()["frame"], {}
    later = frame["split"].iloc[::-1].groupby(frame["company"].iloc[::-1]).cumprod().iloc[::-1] / frame["split"]  # as in prices.wide
    for day in days:
        if pd.Timestamp(day) in frame.index:
            rows, unit = frame.loc[[pd.Timestamp(day)]], later.loc[[pd.Timestamp(day)]].to_numpy()
            values = [(rows[name] / unit).to_numpy() for name in PRICES] + [(rows["volume"] * unit).to_numpy()]
            out[day] = {s: bar for s, *v in zip(rows["symbol"], *values) if (bar := Bar(*map(float, v))).sound()}
    return out


def near(one: float, other: float) -> bool:
    """Within the limit, or a paisa or two apart: for a cheap share one step is already more than 0.1%."""
    return abs(one / other - 1) <= CLOSE_ENOUGH + 1e-9 or abs(one - other) <= 0.011


def gaps(mine: Bar, other: Bar) -> dict[str, float]:
    """The prices that differ too much, and by how much."""
    return {n: getattr(mine, n) / getattr(other, n) - 1 for n in PRICES if not near(getattr(mine, n), getattr(other, n))}


def reason(mine: Bar, other: Bar) -> str:
    """What a difference looks like. It is a hint for a person, not proof."""
    ratio, wrong = [getattr(mine, n) / getattr(other, n) for n in PRICES], gaps(mine, other)
    if abs(ratio[3] - 1) > 0.01 and max(ratio) / min(ratio) - 1 <= 2 * CLOSE_ENOUGH:
        return "all prices differ by one ratio, as after a split"
    if list(wrong) == ["close"]:
        return "only the close differs" + (", and the other one is an estimate" if other.estimated or mine.estimated else "")
    return "the close agrees" if "close" not in wrong else "unexplained"


def against(asked: list[str], mine: dict[str, Bar], other: dict[str, Bar]) -> dict:
    """Every share that was asked for ends up in exactly one place: compared, missing, only here, or in neither."""
    both = [s for s in asked if s in mine and s in other]
    wrong = {s: found for s in both if (found := gaps(mine[s], other[s]))}
    return {"judged": sum(s in other for s in asked), "right": {n: sum(n not in wrong.get(s, ()) for s in both) for n in PRICES}, "differ": {s: (found, reason(mine[s], other[s])) for s, found in wrong.items()},
            "missing": [s for s in asked if s in other and s not in mine], "only_here": [s for s in asked if s in mine and s not in other], "neither": [s for s in asked if s not in mine and s not in other]}


def compare(store: Store, nse=None) -> list[dict]:
    """One entry for each evening reading, oldest first."""
    evening, out = store.readings(EVENING), []
    try:
        printed = official(nse, list(evening)) if nse and evening else {}
    except NoData:
        printed = {}
    for day, asked in evening.items():
        mine = store.bars(day, EVENING)
        others = {"NSE": printed.get(day), "Yahoo": store.bars(day, YAHOO), "Upstox later": store.bars(day, LATER)}
        out.append({"day": day, "asked": len(asked), "got": len(mine), "refused": store.refused(day, EVENING), "against": {name: against(asked, mine, bars) for name, bars in others.items() if bars}})
    return out


def unusable(day: dict) -> str | None:
    """Why a session can't count towards the mark, or None."""
    nse = day["against"].get("NSE")
    if nse is None:
        return "NSE's file for it isn't there"
    if day["asked"] < FEWEST:
        return f"only {day['asked']} shares were asked for, {FEWEST} are needed"
    if nse["judged"] < COVERED * day["asked"]:
        return f"NSE's file has only {nse['judged']} of {day['asked']} shares, {COVERED:.0%} are needed"
    return None


def verdict(days: list[dict]) -> tuple[bool, str]:
    """True only when a person may now review the differences. It never switches the source by itself."""
    good = [d for d in days if not unusable(d)]
    if len(good) < DAYS:
        return False, f"Not ready: {len(good)} of {DAYS} sessions could be fully compared with NSE's official prices"
    span = clock.sessions_between(good[-DAYS]["day"], good[-1]["day"]) + 1
    if span > DAYS + MOST_MISSED:
        return False, f"Not ready: the newest {DAYS} usable sessions are spread over {span}, at most {DAYS + MOST_MISSED} are allowed"
    found = [d["against"]["NSE"] for d in good]
    total = sum(f["judged"] + len(f["only_here"]) for f in found)
    agree = {n: sum(f["right"][n] for f in found) / total for n in PRICES}
    text = ", ".join(f"{n} {part:.2%}" for n, part in agree.items())
    if min(agree.values()) < SHARE:
        return False, f"Not ready: agreement with NSE is {text}. Each must reach {SHARE:.0%}"
    points = sum(len(f[kind]) for f in found for kind in ("differ", "missing", "only_here", "neither"))
    return True, f"Ready for your review, not yet approved: agreement with NSE is {text}. Look at all {points} listed points first"


def report(days: list[dict]) -> str:
    """Every difference, however many, because a person must be able to look at each one."""
    if not days:
        return "No Upstox prices were collected yet"
    lines = []
    for d in days:
        lines.append(f"{d['day']}: {d['got']} of {d['asked']} shares read in the evening" + (f". Doesn't count: {why}" if (why := unusable(d)) else ""))
        for name, a in d["against"].items():
            lines.append(f"  against {name}: " + ", ".join(f"{n} {a['right'][n]}/{a['judged']}" for n in PRICES))
            lines += [f"    {s}: " + ", ".join(f"{n} {gap:+.2%}" for n, gap in found.items()) + f" ({why})" for s, (found, why) in sorted(a["differ"].items(), key=lambda x: -max(map(abs, x[1][0].values())))]
            lines += [f"    {s}: no Upstox price ({d['refused'].get(s, 'no reason kept')})" for s in a["missing"]]
            lines += [f"    {s}: {name} has no price, perhaps suspended or renamed" for s in a["only_here"]]
            lines += [f"    {s}: no price at either ({d['refused'].get(s, 'no reason kept')})" for s in a["neither"]]
    read, day = {d["day"] for d in days}, days[0]["day"]
    missed = [str(x) for n in range((days[-1]["day"] - day).days) if clock.is_session(x := day + timedelta(days=n)) and x not in read]
    return "\n".join([*lines, *([f"Evenings without a reading: {len(missed)} ({', '.join(missed)})"] if missed else []), verdict(days)[1]])


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fees", action="store_true", help="compare the brokers' charges on the recorded paper trades")
    given = parser.parse_args(arguments)
    try:
        if given.fees:
            from src.desk.ledger import Ledger
            from src.risk.broker_fees import fees_report

            print(fees_report(Ledger().read(), datetime.now(IST).date()))
        else:
            from src.dashboard.terminal.nse import Nse

            print(report(compare(Store(), Nse())))
    except (JournalError, sqlite3.Error) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

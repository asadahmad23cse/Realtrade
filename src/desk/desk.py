"""
The signals desk: scans the market after each close, records every signal, runs the paper trades and measures them.

- A signal counts only if it was recorded before the market open at which it would be bought. Otherwise it is `missed`.
- Every signal is followed to its end, also when the risk engine refused it. Only accepted ones use paper money.
- Prices on the day are provisional: Yahoo is unofficial, and its close is often an estimate. So each signal is worked
  out again once NSE's files cover it. Only signals that NSE's prices confirm are evidence for a rule.
- The automatic and the manual account are separate. Both must pass PortfolioRiskGuard, with the limits of config.yaml.
- Nothing here knows a broker.
"""

from __future__ import annotations

import logging
import math
import sqlite3
import threading
from collections import Counter
from datetime import date, datetime, time, timedelta
from functools import wraps
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from src.dashboard.terminal import clock
from src.dashboard.terminal.nse import NoData
from src.experiment.journal import JournalError
from src.risk.india_charges import IST, delivery_charges
from src.risk.kelly import PortfolioRiskGuard, measured, reached
from src.desk import claude, measure, rules, simulate
from src.desk.alone import awake, claim, release
from src.desk.continuity import HELP, Continuity, back_up, finish_crash
from src.desk.history import History
from src.desk.ledger import Ledger, folders
from src.desk.prices import MOST_DIFFERENT, Feed, Panel, first_open
from src.desk.watch import Watch

logger = logging.getLogger(__name__)

READY = time(18, 0)          # when the day's prices are expected to be final
OPENS = time(9, 15)
RISK = 0.5                   # percent of the account lost if the stop holds
WAIT = 5                     # sessions to wait for a missing price before the day counts as one without trading
JUMP = 0.25                  # a daily move this large is usually a missing split or demerger
AUTO, MANUAL = "auto", "manual"


class Refused(ValueError):
    """Something a person asked for can't be done. The text explains why."""


def writes(action):
    """For what a person asks: one at a time, only on a complete record, and copied at once."""
    @wraps(action)
    def work(self, *args, **options):
        with self._person:
            try:
                self.secure()
                answer = action(self, *args, **options)
            except JournalError as error:
                raise Refused(str(error)) from None
            self.copy()
            return answer
    return work


def opening(day: date) -> datetime:
    return datetime.combine(day, OPENS, IST)


def due_session(now: datetime) -> date:
    """The newest session whose daily prices should be complete."""
    day = now.date() if now.time() >= READY else now.date() - timedelta(days=1)
    while not clock.is_session(day):
        day -= timedelta(days=1)
    return day


def next_session(day: date) -> date:
    day += timedelta(days=1)
    while not clock.is_session(day):
        day += timedelta(days=1)
    return day


def plain(reason: str) -> str:
    """The risk engine's reason in everyday words."""
    for start, text in (("Max open positions", "All position places are taken"), ("Class exposure", "Would pass the limit for all Indian shares together"),
                        ("Correlation", "Moves too closely with a share already held"), ("Asset already", "This share is already held"),
                        ("Daily drawdown", "The day's loss limit was reached"), ("Risk unknown", "The risk can't be measured, so nothing is bought"), ("Total drawdown", "The total-loss stop is on until you review it"), ("Portfolio VaR", "Would make a likely bad day too large"), ("Portfolio CVaR", "Would make the worst days too large")):
        if reason.startswith(start):
            return text
    return reason


class Desk:
    LATE = "The signal scan isn't complete"

    def __init__(self, feed: Feed, ledger: Ledger | None = None, config: dict | None = None, now=None, names=None):
        self.feed, self.ledger, self.config = feed, ledger or Ledger(), config or {}
        self.now = now or (lambda: datetime.now(IST))
        self.names = names or (lambda: {})
        self._busy, self._person = threading.Lock(), threading.RLock()
        self._continuity: Continuity | None = None
        self._past: tuple | None = None
        self.state: dict = {"running": False, "last_try": None, "problem": None}

    # ---- the record ----------------------------------------------------------------------------------------

    def continuity(self) -> Continuity:
        places = [Path(f).expanduser() for f in folders(self.config, self.ledger.path)]
        if self._continuity is None or self._continuity.folders != places or self._continuity.path != self.ledger.path:
            self._continuity = Continuity(self.ledger.path, places)
        return self._continuity

    def secure(self) -> None:
        """Before anything is written: this process alone, and a record that holds all its copies hold. Otherwise trading stops."""
        if not claim(self.ledger.name):
            self.state["blocked"] = "Another TradeVex is already writing this paper record"
            raise JournalError(self.state["blocked"])
        finish_crash(self.ledger.path)
        report = self.continuity().check()
        self.state |= {"blocked": report.problem, "backup_notes": report.warnings}
        if report.problem:
            release(self.ledger.name)  # so that a person can recover it while the app is open
            raise JournalError(f"{report.problem}. {HELP}")
        if self.ledger._last and self.ledger._last[1] not in report.live.hashes:  # recovered since
            self.ledger.forget()

    def copy(self) -> None:
        """Keep a checked copy as soon as the record has grown. A failure is an alert, not the end of the scan."""
        problems = []
        for folder in self.continuity().folders:
            try:
                back_up(self.ledger.path, folder)
            except (OSError, sqlite3.Error, JournalError) as error:
                problems.append(f"{folder}: {error}")
        self.state["backup_problem"] = "; ".join(problems) or None

    # ---- set up --------------------------------------------------------------------------------------------

    @property
    def limits(self) -> dict:
        return self.config.get("risk") or {}

    def start(self, now: datetime) -> dict:
        """The starting money and the rules are recorded before the first signal."""
        book = self.ledger.read()
        if "start" not in book["account"]:
            self.ledger.add("account", "start", {"capital": self.capital(), "risk_percent": RISK, "limits": self.limits, "gate": measure.GATE}, now)
        latest = max(self.ledger.read()["account"].values(), key=lambda row: row["_at"])
        if latest["limits"] != self.limits:  # every change of a limit stays visible
            self.ledger.add("account", f"limits:{now.isoformat(timespec='seconds')}", {"limits": self.limits}, now)
        self.ledger.add("method", str(measure.METHOD), {"gate": measure.GATE, "compared_with": "the average of the 500 most traded shares on the signal day, with dividends",
                                                        "counts": "signals recorded in time that NSE's files confirm, after their whole time limit"}, now)
        for rule in rules.STRATEGIES.values():
            self.ledger.add("rules", f"{rule.id}@{rule.version}", rules.definition(rule), now)
            self.ledger.add("code", f"{rule.id}@{rule.version}", {"sha256": rules.code()}, now)
        return self.ledger.read()

    # ---- the daily run -------------------------------------------------------------------------------------

    def run(self, again: bool = False) -> dict:
        """Catch up to the newest finished session. Safe to call at any time and as often as wanted."""
        if not self._busy.acquire(blocking=False):
            return {**self.state, "message": "A scan is already running"}
        now = self.now().astimezone(IST)
        self.state |= {"running": True, "last_try": now.isoformat(timespec="seconds")}
        try:
            self.secure()
            try:
                message = self._run(now, again)
                self._confirm(now)
            finally:
                self.copy()
            self.state["problem"] = None if message.startswith(("Scanned", "Up to date")) else message
        except (NoData, JournalError) as error:
            message = self.state["problem"] = str(error)
        except Exception as error:
            logger.exception("The signal scan failed")
            message = self.state["problem"] = f"The scan stopped with an error ({type(error).__name__}). See the log."
        finally:
            self.state["running"] = False
            self._busy.release()
        return {**self.state, "message": message}

    def _run(self, now: datetime, again: bool) -> str:
        book = self.start(now)
        due, done = due_session(now), max(book["scan"], default=None)
        unfinished = [s for s in book["signal"].values() if self._alive(s, book)]
        if self.feed.loaded and done and done >= due.isoformat() and not self._behind(book, due):
            return f"Up to date with {due}"
        panel = self.feed.load(due, {s["symbol"] for s in unfinished}, again)
        ready = [d.date() for d in panel.days if d.date() <= due and panel.covered(d.date())]
        if not ready:
            return panel.problem or "No prices yet"
        sessions = [d for d in ready if d.isoformat() > done] if done else ready[-1:]
        if sessions:
            found = self._find(panel)
            for day in sessions[:-1]:
                self._record(day, found, panel, now)
        self._settle(panel, ready[-1], now)
        if sessions:
            self._record(sessions[-1], found, panel, now)
            self._settle(panel, ready[-1], now)  # a late signal may already have played out
        if ready[-1] < due:
            return panel.problem or f"Waiting for the prices of {due}"
        return f"Scanned {ready[-1]}" if sessions else f"Up to date with {due}"

    def _behind(self, book: dict, due: date) -> bool:
        """Is a trade waiting for a day that is over?"""
        return any(self._alive(s, book) and date.fromisoformat(s["enter_on"]) <= due and self.state.get("settled") != due.isoformat() for s in book["signal"].values())

    @staticmethod
    def _alive(signal: dict, book: dict) -> bool:
        return signal["id"] not in book["exit"] and book["entry"].get(signal["id"], {}).get("price", 0) is not None

    def _eligible(self, panel: Panel) -> set[str]:
        table = self.feed.table()
        good = table[(table["turnover_rank"] <= rules.SIZE) & ~table["series"].isin(("BE", "BZ")) & ~table["suspect"] & (table["sessions"] >= rules.HISTORY)]
        return set(good["symbol"]) - set(panel.differs)

    def _find(self, panel: Panel) -> dict:
        days = panel.days
        good = self._eligible(panel)
        eligible = pd.DataFrame(np.isin(panel.prices["close"].columns, list(good))[None, :].repeat(len(days), 0), days, panel.prices["close"].columns)
        ends = pd.Series([next_session(d.date()).month != d.month for d in days], days)
        return {**rules.find(panel.prices, eligible, ends), "eligible": good}

    def _record(self, day: date, found: dict, panel: Panel, now: datetime) -> None:
        """Write one day's scan: first the signals with the decision on each, then the scan itself as proof that the day is complete."""
        stamp, enter_on = pd.Timestamp(day), next_session(day)
        late = now >= opening(enter_on)
        plans = rules.on_day(found, stamp)
        estimated = stamp in panel.estimated
        queue = sorted(plans, key=lambda p: (p["place"], list(rules.STRATEGIES).index(p["strategy"])))  # one from each rule in turn
        account, known = None if late else self.account(AUTO, panel), set(self.ledger.read()["signal"])
        for plan in queue:
            key = f"{day}:{plan['strategy']}:{plan['symbol']}"
            if key in known:  # an interrupted scan goes on where it stopped
                continue
            row = {**plan, "id": key, "origin": AUTO, "day": day.isoformat(), "enter_on": enter_on.isoformat(), "close_estimated": estimated, "late": late}
            if late:
                row |= {"decision": "missed", "reason": "Found after the market had opened", "quantity": 0}
            else:
                row |= self._decide({**plan, "day": day.isoformat()}, account, panel)
                if row["decision"] == "accepted":
                    account["positions"].append(self._position(plan["symbol"], row["quantity"] * plan["limit"], account["equity"]))
            self.ledger.add("signal", key, row, now)
        counts = Counter(p["strategy"] for p in plans)
        analysed = [s for s in found["eligible"] if s in panel.prices["close"] and pd.notna(panel.prices["close"].at[stamp, s])]
        self.ledger.add("scan", day.isoformat(), {"analysed": len(analysed), "universe": rules.SIZE, "signals": {s: counts.get(s, 0) for s in rules.STRATEGIES}, "late": late, "close_estimated": estimated,
                                                  "source": "NSE files" if day <= panel.nse_to else "Yahoo", "differs": len(panel.differs)}, now)

    def _settle(self, panel: Panel, through: date, now: datetime) -> None:
        """Enter and leave trades with the days that are now over."""
        book = self.ledger.read()
        for signal in list(book["signal"].values()):
            first = date.fromisoformat(signal["enter_on"])
            if not self._alive(signal, book) or first > through or signal["symbol"] not in panel.prices["close"]:
                continue
            bars = panel.bars(signal["symbol"], first, through)
            if bars.empty or bars.index[0].date() != first:
                continue
            scale, entry = self._scale(signal, panel), book["entry"].get(signal["id"])
            holes, waits = self._holes(bars, panel, through)
            level = lambda name, scale=scale, signal=signal: None if signal.get(name) is None else signal[name] * scale  # noqa: E731
            if entry is None:
                if waits[0]:  # the price may still come, so nothing is decided yet
                    continue
                price, why = simulate.enter(bars.iloc[0].to_numpy(), level("stop") or 0.0, level("limit"))
                if holes[0]:
                    why = f"No price came within {WAIT} sessions"
                entry = {"price": None if price is None else round(price / scale, 4), "day": first.isoformat(), "reason": why}
                self.ledger.add("entry", signal["id"], entry, now)
            if entry["price"] is None:
                continue
            asked = book["close_request"].get(signal["id"])
            leave = None if asked is None else int((bars.index < pd.Timestamp(asked["sell_on"])).sum())
            end = simulate.follow(bars.to_numpy(), entry["price"] * scale, level("stop"), level("target"), signal["hold"], leave)
            if end["closed"] and not waits[:end["row"]].any():  # the stop may have been reached on a missing day
                row, missing = self._exit(signal, entry, end, bars, panel, scale), int(holes[:end["row"]].sum())
                self.ledger.add("exit", signal["id"], row | ({"doubtful": True, "missing": missing} if missing else {}), now)
        self.state["settled"] = through.isoformat()

    @staticmethod
    def _holes(bars: pd.DataFrame, panel: Panel, through: date) -> tuple[np.ndarray, np.ndarray]:
        """
        Days on which the price source gave nothing, and those of them whose price may still come.

        NSE's files list every trade, so a day missing there had none. Yahoo's gaps prove nothing.
        """
        holes = ~np.isfinite(bars[["open", "high", "low"]].to_numpy(float)).all(axis=1)
        holes &= np.array([panel.nse_to is None or d.date() > panel.nse_to for d in bars.index])
        return holes, holes & np.array([clock.sessions_between(d.date(), through) < WAIT for d in bars.index])

    def unpriced(self, panel: Panel | None) -> list[dict]:
        """Accepted trades without a price on the newest day. Their stop can't be watched."""
        if panel is None:
            return []
        book, last, out = self.ledger.read(), panel.days[-1], []
        for key, signal in book["signal"].items():
            if signal["decision"] != "accepted" or not self._alive(signal, book) or pd.Timestamp(signal["enter_on"]) > last:
                continue
            closes = panel.prices["close"].get(signal["symbol"], pd.Series(dtype=float)).dropna()
            if key not in book["entry"] or closes.empty or closes.index[-1] < last:
                out.append({"symbol": signal["symbol"], "bought": key in book["entry"], "since": closes.index[-1].date().isoformat() if len(closes) else None})
        return out

    def alerts(self) -> list[dict]:
        """What a person should know about now. The page and the Windows notifications both use this."""
        record, found = self.integrity(), []
        add = lambda level, text, detail: found.append({"level": level, "text": text, "detail": detail, "page": "signals"})  # noqa: E731
        if self.state.get("blocked"):
            add("critical", "Paper trading is stopped", f"{self.state['blocked']}. Nothing is bought or recorded. {HELP}")
            return found
        if record["state"] == "problem":
            add("critical", "The signal record was changed", record["text"])
            return found
        if self.state["problem"]:
            add("warning", self.LATE, self.state["problem"])
        if self.state.get("backup_problem"):
            add("critical", "The signal record wasn't backed up", self.state["backup_problem"])
        elif notes := self.state.get("backup_notes"):
            add("warning", "A backup needs attention", "; ".join(notes))
        panel = self.feed.loaded
        if missing := self.unpriced(panel):
            add("critical", "No price for a paper trade", "; ".join(f"{m['symbol']}: " + (f"last price {m['since']}, its stop isn't watched" if m["bought"] else "its purchase waits for a price") for m in missing))
        if panel is not None and "start" in self.ledger.read()["account"]:
            most = PortfolioRiskGuard(self.limits).max_total_dd_pct
            if not measured(most):
                add("critical", "The total-loss limit can't be read", "Nothing is bought until risk.max_total_drawdown_pct in config.yaml is a number.")
                return found
            for origin, name in ((AUTO, "automatic"), (MANUAL, "manual")):
                if reached(deep := self.drop(origin, self.curve(origin, panel)), most):
                    add("critical", f"Total-loss stop: {name} paper account", f"It fell {deep:.1f}% from its peak, and the limit is {most:g}%. No new purchases until you review it (docs/signals.md).")
        return found

    @staticmethod
    def _scale(signal: dict, panel: Panel) -> float:
        """A split or bonus after the signal changes all its prices by one ratio. Smaller differences are only corrected closes."""
        stamp = pd.Timestamp(signal["day"])
        now = panel.prices["close"][signal["symbol"]].get(stamp)
        ratio = now / signal["close"] if now and math.isfinite(now) else 1.0
        return float(ratio) if abs(ratio - 1) > 0.08 else 1.0

    def _confirm(self, now: datetime) -> None:
        """
        Work out each signal again from NSE's files alone, once they cover its whole time limit. Written once, never edited.

        Evidence is a signal that NSE's closing prices give too, with the result at NSE's prices. Anything else stays in
        the record as exploratory. The paper account keeps what was traded on the day.
        """
        book, newest = self.ledger.read(), self.feed.official_to()
        version = {name: rule.version for name, rule in rules.STRATEGIES.items()}
        todo = [s for s in book["signal"].values() if s["origin"] == AUTO and not s["late"] and f"{s['id']}@{measure.METHOD}" not in book["check"] and s["version"] == version[s["strategy"]] and date.fromisoformat(s["day"]) < newest]
        days = [d for d, scan in book["scan"].items() if not scan["late"] and f"{d}@{measure.METHOD}" not in book["day_check"] and date.fromisoformat(d) <= newest]
        if not (todo or days) or self.state.get("confirmed_to") == newest.isoformat():
            return
        official = self.feed.official()
        past, place = official.history, {d.date().isoformat(): k for k, d in enumerate(official.history.days)}

        def covered(first: str, last: int) -> bool:
            """NSE's files hold every session from the first day to the last one, and the corporate actions up to it."""
            if first not in place or last >= len(past.days) or official.actions_to is None or official.actions_to < past.days[last].date():
                return False
            day, end = date.fromisoformat(first), past.days[last].date()
            while day < end:  # special sessions, such as Diwali's, may be on file without being in the calendar
                day += timedelta(days=1)
                if clock.is_session(day) and day.isoformat() not in place:
                    return False
            return True

        for day in days:
            recorded = [s for s in book["signal"].values() if s["day"] == day and s["origin"] == AUTO]
            if not covered(day, place.get(day, len(place))) or any(s["version"] != version[s["strategy"]] for s in recorded):
                continue
            stamp, mine = past.days[place[day]], {(s["strategy"], official.company(s["symbol"], past.days[place[day]])) for s in recorded}
            theirs = {(p["strategy"], p["symbol"]) for p in rules.on_day(past.found, stamp)}
            names = official.symbols.loc[[stamp]].set_index("company")["symbol"]
            self.ledger.add("day_check", f"{day}@{measure.METHOD}", {"day": day, "official": len(theirs), "both": len(mine & theirs), "only_recorded": len(mine - theirs),
                                                                     "not_recorded": sorted(f"{s}:{names.get(c, c)}" for s, c in theirs - mine)}, now)
        waiting = False
        for signal in todo:
            if not covered(signal["day"], place.get(signal["day"], len(place)) + 1 + signal["hold"]):
                continue
            found = self._check_signal(signal, official, place[signal["day"]])
            if found is None:
                waiting = True
                continue
            self.ledger.add("check", f"{signal['id']}@{measure.METHOD}", {"signal": signal["id"], "method": measure.METHOD, "nse_to": newest.isoformat(), **found}, now)
        self.state["confirmed_to"] = newest.isoformat()
        if waiting:
            logger.info("Some signals still wait for a day on which they could be sold")

    @staticmethod
    def _check_signal(signal: dict, official, day: int) -> dict | None:
        past, company = official.history, official.company(signal["symbol"], official.history.days[day])
        no = lambda text, **more: {"standing": "exploratory", "text": text, **more}  # noqa: E731
        if company is None:
            return no("Not among NSE's most traded shares that day")
        i = past.column[company]
        unit, close = past.unit(day, i), past.raw["close"][day, i]
        if not math.isfinite(close):
            return no("NSE has no price for the signal day")
        close, seen = close / unit, {"close": round(close / unit, 4)}
        if abs(close / signal["close"] - 1) > MOST_DIFFERENT:
            return no("NSE's close is more than 1% from the price used", **seen)
        if not past.found[signal["strategy"]]["hit"].iat[day, i]:
            return no("NSE's prices give no signal", **seen)
        level = lambda name: None if signal.get(name) is None else signal[name] * unit  # noqa: E731
        what, result = past.play(i, day, level("stop"), level("target"), level("limit"), signal["hold"])
        if what in ("still open", "too recent"):
            return None
        if what == "not bought":
            return {"standing": "not bought", "text": result["reason"], **seen}
        if what != "trade":
            return no("A demerger or unclear split makes the result unusable", **seen)
        result |= {k: result[k] / unit for k in ("entry", "price", "dividends")}
        if result["ahead"] is None:
            return no("Too few shares to compare with", **seen)
        return {"standing": "confirmed", "text": "NSE's prices confirm it", **seen, "result": {k: round(v, 6) if isinstance(v, float) else v for k, v in result.items()}}

    def _exit(self, signal: dict, entry: dict, end: dict, bars: pd.DataFrame, panel: Panel, scale: float) -> dict:
        day, price, paid = bars.index[end["row"]], end["price"] / scale, end["dividends"] / scale
        result = simulate.percent_result(entry["price"], price, paid, day.date())
        risk = 1 - signal["stop"] / entry["price"] if signal.get("stop") else None
        if self._past is None or self._past[0] is not panel:
            self._past = (panel, History(panel.prices))
        past = self._past[1]
        made = panel.days.searchsorted(pd.Timestamp(signal["day"]), side="right") - 1
        market = past.market(made, panel.days.get_loc(bars.index[0]), panel.days.get_loc(day), end["at_open"])["market"]
        row = {"price": round(price, 4), "day": day.date().isoformat(), "reason": end["reason"], "sessions": end["sessions"], "dividends": round(paid, 4),
               "gross": round(result["gross"], 6), "costs": round(result["costs"], 6), "net": round(result["net"], 6), "r": round(result["net"] / risk, 4) if risk else None,
               "market": None if market is None else round(market, 6), "worst": round(end["worst"], 6), "best": round(end["best"], 6),
               # A sale far below the day before can be a demerger that the price files don't explain. A person should look.
               "doubtful": end["row"] > 0 and end["reason"] == "gap" and bool(end["price"] < 0.75 * np.nanmax([*bars["close"].iloc[:end["row"]].tail(1), 0]))}
        if signal["quantity"]:
            row["money"] = {k: round(v, 2) for k, v in simulate.money_result(signal["quantity"], entry["price"], price, paid, day.date()).items()}
        return row

    # ---- accounts and risk ---------------------------------------------------------------------------------

    @staticmethod
    def _position(symbol: str, value: float, equity: float) -> dict:
        return {"asset": f"{symbol}.NS", "asset_class": "indian_stock", "signal": "BUY", "position_size_pct": 100 * value / equity, "symbol": symbol}

    def curve(self, origin: str, panel: Panel | None) -> list[dict]:
        """The account's value after each session since it began. Costs are booked when they occur."""
        book = self.ledger.read()
        start = book["account"].get("start")
        if start is None or panel is None:
            return []
        trades = [(s, book["entry"][k], book["exit"].get(k)) for k, s in book["signal"].items()
                  if s["origin"] == origin and s["quantity"] and s["decision"] == "accepted" and book["entry"].get(k, {}).get("price")]
        first = min(book["scan"], default=None)
        if first is None:
            return []
        days = panel.days[panel.days >= pd.Timestamp(first)]
        value = pd.Series(0.0, days)
        held = pd.Series(0.0, days)
        for signal, entry, end in trades:
            begun, over = pd.Timestamp(entry["day"]), pd.Timestamp(end["day"]) if end else None
            bought = signal["quantity"] * entry["price"]
            spent = delivery_charges("BUY", bought, simulate.rates_day(begun.date())).total + simulate.SLIPPAGE * bought
            scale = self._scale(signal, panel)
            marks = panel.prices["close"][signal["symbol"]].ffill().reindex(days) / scale if signal["symbol"] in panel.prices["close"] else pd.Series(entry["price"], days)
            paid = (panel.prices["dividend"][signal["symbol"]].reindex(days).where(days > begun).fillna(0).cumsum() / scale if signal["symbol"] in panel.prices["dividend"] else 0.0)
            open_days = (days >= begun) & ((days < over) if end else True)
            value += ((signal["quantity"] * (marks + paid) - bought - spent).where(open_days, 0.0)).fillna(0.0)
            held += ((signal["quantity"] * marks).where(open_days, 0.0)).fillna(0.0)
            if end:
                value += pd.Series(np.where(days >= over, end["money"]["net"], 0.0), days)
        capital = start["capital"]
        return [{"day": d.date().isoformat(), "value": round(capital + float(v), 2), "held": round(float(h), 2)} for d, v, h in zip(days, value, held)]

    def capital(self) -> float:
        start = self.ledger.read()["account"].get("start")
        return float(start["capital"] if start else (self.config.get("portfolio") or {}).get("initial_capital", 100_000))

    def account(self, origin: str, panel: Panel) -> dict:
        """What the risk engine must know before the next decision. Orders waiting for the open count as held."""
        book = self.ledger.read()
        capital, line = book["account"]["start"]["capital"], self.curve(origin, panel)
        equity = line[-1]["value"] if line else capital
        before = line[-2]["value"] if len(line) > 1 else capital
        positions = []
        for key, signal in book["signal"].items():
            if signal["origin"] != origin or signal["decision"] != "accepted" or not self._alive(signal, book):
                continue
            entry = book["entry"].get(key)
            closes = panel.prices["close"].get(signal["symbol"])
            last = float(closes.dropna().iloc[-1]) / self._scale(signal, panel) if closes is not None and closes.notna().any() else signal["close"]
            positions.append(self._position(signal["symbol"], signal["quantity"] * (last if entry else signal.get("limit") or signal["close"]), equity))
        return {"equity": equity, "day": 100 * (equity / before - 1), "positions": positions, "line": line, "drop": self.drop(origin, line)}

    def drop(self, origin: str, line: list[dict]) -> float:
        """The deepest fall from the account's peak, in percent, since it began or was last reviewed. A later recovery doesn't undo it."""
        since = max((r["day"] for r in self.ledger.read()["review"].values() if r["account"] == origin), default=None)
        peak, deepest = None if since else self.capital(), 0.0
        for point in line:
            if since and point["day"] <= since:
                peak = point["value"]
                continue
            peak = max(peak or point["value"], point["value"])
            deepest = max(deepest, 100 * (1 - point["value"] / peak))
        return deepest

    def _tail(self, positions: list[dict], panel: Panel) -> tuple[float, float]:
        """One-day loss, in percent of the account, that these holdings would have passed on 5% of the last year's days, and the average beyond it."""
        closes = panel.prices["close"]
        known = [p for p in positions if p["symbol"] in closes]
        if not known:
            return 0.0, 0.0
        returns = closes[[p["symbol"] for p in known]].ffill().pct_change().tail(250).fillna(0.0)
        day = (returns.to_numpy() * np.array([p["position_size_pct"] for p in known])).sum(axis=1)
        cut = float(np.percentile(day, 5))
        return max(-cut, 0.0), max(-float(day[day <= cut].mean()), 0.0)

    def _check(self, symbol: str, value: float, account: dict, panel: Panel) -> tuple[bool, str]:
        new = self._position(symbol, value, account["equity"])
        var, tail = self._tail([*account["positions"], new], panel)
        history = {p["asset"]: panel.prices["close"][p["symbol"]].ffill().pct_change().tail(60) for p in (*account["positions"], new) if p["symbol"] in panel.prices["close"]}
        allowed, reason = PortfolioRiskGuard(self.limits).check_all(SimpleNamespace(**new), account["positions"], account["day"], var, tail, price_history=history, total_drawdown_pct=account["drop"])
        if allowed and new["position_size_pct"] > self.limits.get("max_position_size_pct", 5.0) + 1e-6:
            return False, "Larger than one position may be"
        return allowed, "Within every limit" if allowed else plain(reason)

    def size(self, price: float, stop: float | None, equity: float, risk: float = RISK) -> int:
        """Whole shares: the smaller of what the accepted loss and the position limit allow, at the highest price that may be paid."""
        most = equity * self.limits.get("max_position_size_pct", 5.0) / 100
        by_limit = most / price
        by_loss = equity * risk / 100 / (price - stop) if stop else by_limit
        return math.floor(min(by_limit, by_loss) + 1e-9)

    def _decide(self, plan: dict, account: dict, panel: Panel) -> dict:
        moves = panel.prices["close"][plan["symbol"]].loc[:pd.Timestamp(plan["day"])].dropna().tail(rules.HISTORY + 1).pct_change().abs()
        if (moves > JUMP).any():  # mostly a split or demerger missing from the files, which distorts the signal
            return {"decision": "rejected", "reason": "Unexplained price jump in the past year, so the signal may be wrong", "quantity": 0}
        quantity = self.size(plan["limit"], plan["stop"], account["equity"])
        if not quantity:
            return {"decision": "rejected", "reason": "One share costs more than a position may", "quantity": 0}
        allowed, reason = self._check(plan["symbol"], quantity * plan["limit"], account, panel)
        return {"decision": "accepted" if allowed else "rejected", "reason": reason, "quantity": quantity if allowed else 0}

    # ---- manual paper trades -------------------------------------------------------------------------------

    def panel(self, extra: set[str] = frozenset()) -> Panel | None:
        """The prices of the newest scan. Never asks for anything new, so pages stay quick."""
        kept = self.feed.loaded
        if kept and extra <= set(kept.prices["close"].columns):
            return kept
        book = self.ledger.read()
        held = {s["symbol"] for s in book["signal"].values() if self._alive(s, book)} | set(extra)
        known = set(self.feed.table()["symbol"])
        return self.feed.load(due_session(self.now().astimezone(IST)), {s for s in held if s in known})

    @writes
    def preview(self, symbol: str, stop: float | None, target: float | None, hold: int | None, risk: float) -> dict:
        now = self.now().astimezone(IST)
        if symbol not in set(self.feed.table()["symbol"]):
            raise Refused(f"{symbol} isn't in the newest NSE file")
        self.start(now)
        panel = self.panel({symbol})
        closes = panel.prices["close"][symbol].dropna()
        if closes.empty:
            raise Refused(f"No price for {symbol}")
        close, day = float(closes.iloc[-1]), closes.index[-1].date()
        if stop is not None and not 0 < stop < close:
            raise Refused(f"The stop must be below the last close, {close:,.2f}")
        if target is not None and not target > close:
            raise Refused(f"The target must be above the last close, {close:,.2f}")
        if not 0.05 <= risk <= 5:
            raise Refused("The accepted loss must be between 0.05% and 5%")
        if hold is not None and not 1 <= hold <= 250:
            raise Refused("The time limit must be 1 to 250 sessions")
        account = self.account(MANUAL, panel)
        quantity = self.size(close, stop, account["equity"], risk)
        allowed, reason = self._check(symbol, quantity * close, account, panel) if quantity else (False, "One share costs more than a position may")
        costs = simulate.money_result(quantity, close, stop or close, 0.0, now.date()) if quantity else None
        return {"symbol": symbol, "close": round(close, 2), "day": day.isoformat(), "stop": stop, "target": target, "hold": hold, "quantity": quantity, "value": quantity * close,
                "loss": -costs["net"] if costs and stop else None, "costs": costs["charges"] + costs["slippage"] if costs else None,
                "reward_risk": (target - close) / (close - stop) if stop and target else None, "allowed": allowed, "reason": reason,
                "enter_on": first_open(now).isoformat(), "close_estimated": closes.index[-1] in panel.estimated, "equity": account["equity"]}

    @writes
    def open_trade(self, symbol: str, stop: float | None, target: float | None, hold: int | None, risk: float, note: str = "") -> dict:
        """Record a person's paper trade. It is bought at the next open and can't be dated back. Refused ones are recorded too."""
        found, now = self.preview(symbol, stop, target, hold, risk), self.now().astimezone(IST)
        key = f"{now:%Y-%m-%dT%H:%M:%S}:manual:{symbol}"
        row = {k: found[k] for k in ("symbol", "close", "stop", "target", "hold", "close_estimated", "day", "enter_on")}
        row |= {"id": key, "origin": MANUAL, "strategy": MANUAL, "version": 0, "place": 1, "limit": None, "atr": None, "late": False, "evidence": [], "note": note.strip()[:500],
                "decision": "accepted" if found["allowed"] else "rejected", "reason": found["reason"], "quantity": found["quantity"] if found["allowed"] else 0}
        self.ledger.add("signal", key, row, now)
        return {"id": key, "accepted": found["allowed"], "reason": found["reason"]}

    @writes
    def close_trade(self, key: str) -> dict:
        book, now = self.ledger.read(), self.now().astimezone(IST)
        signal = book["signal"].get(key)
        if signal is None or signal["origin"] != MANUAL:
            raise Refused("Only your own paper trades can be closed here. Automatic ones must run by their rule.")
        if signal["decision"] != "accepted" or not self._alive(signal, book):
            raise Refused("This trade isn't open")
        if key in book["close_request"]:
            raise Refused("You already asked to close it")
        if now < opening(date.fromisoformat(signal["enter_on"])):
            self.ledger.add("entry", key, {"price": None, "day": now.date().isoformat(), "reason": "You cancelled it before the open"}, now)
            return {"message": "Cancelled before it was bought"}
        sell_on = first_open(now)
        if sell_on <= date.fromisoformat(signal["enter_on"]):
            sell_on = next_session(date.fromisoformat(signal["enter_on"]))
        self.ledger.add("close_request", key, {"sell_on": sell_on.isoformat()}, now)
        return {"message": f"It will be sold at the open on {sell_on:%d %b}"}

    # ---- Claude --------------------------------------------------------------------------------------------

    def waiting(self, ids: list[str] | None = None) -> list[dict]:
        """Signals that can still be assessed, because their market open lies ahead. Accepted ones come first."""
        now, book = self.now().astimezone(IST), self.ledger.read()
        done = {a["signal"] for a in book["assessment"].values()}
        found = [s for s in book["signal"].values() if not s["late"] and s["id"] not in done and s["id"] not in book["entry"] and now < opening(date.fromisoformat(s["enter_on"]))
                 and (ids is None or s["id"] in ids)]
        return sorted(found, key=lambda s: (s["decision"] != "accepted", s["place"]))[:claude.MOST_SIGNALS]

    def question(self, kind: str, ids: list[str] | None = None) -> str:
        if kind == "brief":
            return claude.brief_question(first_open(self.now().astimezone(IST)))
        found = self.waiting(ids)
        if not found:
            raise Refused("No signal is waiting for an assessment. They must be written before the market opens.")
        return claude.question(found, self.names())

    @writes
    def save_answer(self, kind: str, text: str, way: str = "pasted", model: str | None = None) -> dict:
        """Check and lock an answer. Which model wrote a pasted one can't be known, so it isn't claimed."""
        now = self.now().astimezone(IST)
        if kind == "brief":
            found = claude.read_brief(text, now.date())
            self.ledger.add("brief", claude.stamp(now), {**found, "for": first_open(now).isoformat(), "way": way, "model": model}, now)
            return {"saved": 1}
        found = claude.read_answer(text, self.waiting(), now.date())
        for row in found:
            self.ledger.add("assessment", row["signal"], {**row, "way": way, "model": model}, now)
        return {"saved": len(found)}

    def ask_claude(self, kind: str) -> dict:
        """The direct, paid call. Runs only when a person turned it on, and at most a few times a day."""
        setting, now = claude.state(self.config.get("claude") or {}), self.now().astimezone(IST)
        if not setting["ready"]:
            raise Refused(setting["text"])
        book = self.ledger.read()
        used = {r["_at"] for k in ("assessment", "brief") for r in book[k].values() if r["way"] == "direct" and r["_at"].astimezone(IST).date() == now.date()}
        if len(used) + self.state.get("failed_calls", {}).get(now.date().isoformat(), 0) >= setting["daily"]:
            raise Refused(f"Today's limit of {setting['daily']} questions is used")
        try:
            text, model = claude.ask(self.question(kind), claude.BRIEF if kind == "brief" else claude.ANSWER)
            return self.save_answer(kind, text, "direct", model)
        except claude.Unusable:
            self.state["failed_calls"] = {now.date().isoformat(): self.state.get("failed_calls", {}).get(now.date().isoformat(), 0) + 1}
            raise

    # ---- what the pages show -------------------------------------------------------------------------------

    def rows(self, panel: Panel | None = None) -> list[dict]:
        """Every signal with its present state, newest first."""
        book, now = self.ledger.read(), self.now().astimezone(IST)
        panel = panel or self.feed.loaded
        names, out = self.names(), []
        notes: dict[str, list] = {}
        for key, note in book["assessment"].items():
            notes.setdefault(note["signal"], []).append({**note, "at": note["_at"].isoformat()})
        for key, s in book["signal"].items():
            entry, end, asked = book["entry"].get(key), book["exit"].get(key), book["close_request"].get(key)
            bought = bool(entry and entry["price"])
            status = "closed" if end else "open" if bought else "expired" if entry else "waiting"
            row = {k: v for k, v in s.items() if k not in ("_at", "evidence")} | {
                "name": names.get(s["symbol"], ""), "recorded_at": s["_at"].isoformat(), "status": status, "trade": "missed" if s["late"] else s["decision"],
                "entry": entry["price"] if bought else None, "entry_reason": entry["reason"] if entry and not bought else None, "close_on": asked["sell_on"] if asked else None,
                "planned_reward_risk": (s["target"] - s["close"]) / (s["close"] - s["stop"]) if s["target"] and s["stop"] else None,
                "assessment": notes.get(key, [None])[-1], "price": None, "price_day": None, "exit": None, "money": None}
            for name in ("gross", "net", "costs", "r", "market", "sessions", "worst", "best", "dividends"):
                row[name] = None
            risk = 1 - s["stop"] / row["entry"] if bought and s["stop"] else None
            if end:
                row |= {k: end.get(k) for k in ("gross", "net", "costs", "r", "market", "sessions", "worst", "best", "dividends", "money")}
                row |= {"exit": end["price"], "exit_day": end["day"], "exit_reason": simulate.REASONS[end["reason"]], "price": end["price"], "price_day": end["day"]}
            elif panel is not None and s["symbol"] in panel.prices["close"]:
                scale = self._scale(s, panel)
                closes = panel.prices["close"][s["symbol"]].dropna()
                row |= {"price": float(closes.iloc[-1]) / scale, "price_day": closes.index[-1].date().isoformat()}
                if bought:
                    bars = panel.bars(s["symbol"], date.fromisoformat(s["enter_on"]), closes.index[-1].date())
                    at = simulate.follow(bars.to_numpy(), entry["price"] * scale, None, None, None)
                    result = simulate.percent_result(entry["price"], row["price"], at["dividends"] / scale, closes.index[-1].date())
                    row |= {k: result[k] for k in ("gross", "net", "costs")} | {"r": result["net"] / risk if risk else None, "sessions": at["sessions"], "worst": at["worst"],
                                                                               "best": at["best"], "dividends": at["dividends"] / scale}
                    if s["quantity"]:
                        row["money"] = simulate.money_result(s["quantity"], entry["price"], row["price"], at["dividends"] / scale, closes.index[-1].date())
            row["doubtful"], check = bool(end and end.get("doubtful")), book["check"].get(f"{key}@{measure.METHOD}")
            row["check"] = {k: v for k, v in check.items() if k != "_at"} if check else None
            row["standing"] = None if s["origin"] != AUTO else "missed" if s["late"] else check["standing"] if check else "provisional"
            row["equal"] = {k: row[k] for k in ("gross", "net", "costs", "r")}
            if row["money"]:  # a real size also pays the flat demat fee, so the percentage must match the rupees
                spent = row["money"]["invested"]
                row |= {"gross": row["money"]["gross"] / spent, "costs": (row["money"]["charges"] + row["money"]["slippage"]) / spent, "net": row["money"]["net"] / spent}
                row["r"] = row["net"] / risk if risk else None
            row["ahead"] = row["net"] - row["market"] if row["net"] is not None and row["market"] is not None else None
            row["stop_risk"] = s["quantity"] * ((row["entry"] or s["close"]) - s["stop"]) if s["quantity"] and s["stop"] else None
            row["to_open"] = status == "waiting" and not s["late"] and now < opening(date.fromisoformat(s["enter_on"]))
            out.append(row)
        return sorted(out, key=lambda r: (r["recorded_at"], r["place"] * -1), reverse=True)

    def detail(self, key: str) -> dict:
        """Everything known about one signal, for its opened row."""
        book = self.ledger.read()
        if key not in book["signal"]:
            raise NoData("This signal isn't in the record")
        signal = book["signal"][key]
        steps = [{"at": signal["_at"].isoformat(), "text": "Signal recorded" if signal["origin"] == AUTO else "You entered the trade", "detail": signal["reason"]}]
        if entry := book["entry"].get(key):
            steps.append({"at": entry["day"], "text": "Bought at the open" if entry["price"] else "Not bought", "detail": entry["reason"] or f"₹{entry['price']:,.2f}"})
        if asked := book["close_request"].get(key):
            steps.append({"at": asked["_at"].isoformat(), "text": "You asked to close it", "detail": f"Sold at the open on {asked['sell_on']}"})
        if end := book["exit"].get(key):
            steps.append({"at": end["day"], "text": "Sold", "detail": f"{simulate.REASONS[end['reason']]}, ₹{end['price']:,.2f}"})
        rule = book["rules"].get(f"{signal['strategy']}@{signal['version']}")
        return {"id": key, "evidence": signal["evidence"], "note": signal.get("note"), "steps": steps, "rule": {k: v for k, v in rule.items() if k != "_at"} if rule else None,
                "assessments": [{**a, "_at": None, "at": a["_at"].isoformat()} for a in book["assessment"].values() if a["signal"] == key]}

    def finished(self, rows: list[dict]) -> list[dict]:
        """Ended trades at the prices of the day, before any check. They show how it goes but prove nothing. Each counts the same, without the fee that depends on its size."""
        return [{**r, **r["equal"], "reason": r["exit_reason"], "month": r["enter_on"][:7]} for r in rows if r["status"] == "closed" and r["trade"] != "missed" and not r["doubtful"]]

    def evidence(self, rows: list[dict]) -> list[dict]:
        """Signals that NSE's files confirmed, with the result at NSE's prices. Only these can count for a rule."""
        return [{**r["check"]["result"], "reason": simulate.REASONS[r["check"]["result"]["reason"]], "assessment": r["assessment"], "strategy": r["strategy"], "version": r["version"]}
                for r in rows if r["check"] and r["check"]["standing"] == "confirmed"]

    def summary(self, benchmark: list | None = None) -> dict:
        """Everything the workspace needs in one answer."""
        book, panel, now = self.ledger.read(), self.feed.loaded, self.now().astimezone(IST)
        rows = self.rows(panel)
        ended, proof = [r for r in self.finished(rows) if r["origin"] == AUTO], self.evidence(rows)

        def one(name: str, version: int) -> dict:
            """One version of one rule. Versions never share a figure."""
            mine = lambda found: [r for r in found if (r["strategy"], r["version"]) == (name, version)]  # noqa: E731
            checked = measure.summarise(mine(proof))
            return {"forward": measure.summarise(mine(ended)), "checked": checked, "gate": measure.gate(checked), "signals": len(mine(rows)),
                    "standings": dict(Counter(r["standing"] for r in mine(rows)))}
        kinds = {name: {"rule": rules.definition(rule), **one(name, rule.version)} for name, rule in rules.STRATEGIES.items()}
        used = sorted({(r["strategy"], r["version"]) for r in rows if r["origin"] == AUTO})
        current = {(name, rule.version) for name, rule in rules.STRATEGIES.items()}
        now_used = [r for r in ended if (r["strategy"], r["version"]) in current]
        earlier = [{"strategy": s, "version": v, **one(s, v)} for s, v in used if (s, v) not in current]
        accounts = {}
        for origin in (AUTO, MANUAL):
            line = self.curve(origin, panel)
            live = [r for r in rows if r["origin"] == origin and r["trade"] == "accepted" and r["status"] in ("open", "waiting")]
            capital = self.capital()
            over = [r for r in rows if r["origin"] == origin and r["trade"] == "accepted" and r["status"] == "closed"]
            accounts[origin] = {"capital": capital, "line": line, "value": line[-1]["value"] if line else capital, "held": line[-1]["held"] if line else 0.0,
                                "open": sum(r["status"] == "open" for r in live), "waiting": sum(r["status"] == "waiting" for r in live), "closed": len(over),
                                "realised": sum(r["money"]["net"] for r in over), "costs": sum(r["money"]["charges"] + r["money"]["slippage"] for r in over),
                                "stop_risk": sum(r["stop_risk"] or 0 for r in live if r["status"] == "open")}
        scans = [{"day": k, **{x: v for x, v in s.items() if x != "_at"}, "at": s["_at"].isoformat()} for k, s in sorted(book["scan"].items(), reverse=True)]
        briefs = [{**{x: v for x, v in b.items() if x != "_at"}, "at": b["_at"].isoformat()} for b in book["brief"].values()]
        since = scans[-1]["day"] if scans else None
        return {"now": now.isoformat(), "rows": rows, "strategies": kinds, "earlier": earlier, "accounts": accounts, "scans": scans[:60], "since": since, "state": {k: self.state.get(k) for k in ("running", "last_try", "problem")},
                "integrity": self.ledger.integrity(), "finished": measure.summarise(now_used), "claude": {**claude.state(self.config.get("claude") or {}), "waiting": len(self.waiting()), "score": claude.score([r for r in proof if (r["strategy"], r["version"]) in current])},
                "brief": max(briefs, key=lambda b: b["at"]) if briefs else None, "gate": measure.GATE, "limits": self.limits, "next_scan": self.next_scan(now).isoformat(),
                "benchmark": [p for p in benchmark or [] if since and p[0] >= since], "slippage": simulate.SLIPPAGE, "risk_percent": RISK,
                "prices_to": panel.days[-1].date().isoformat() if panel is not None else None, "official_to": self.official_to(), "day_checks": [{k: v for k, v in c.items() if k != "_at"} for c in book["day_check"].values()],
                "estimated": bool(panel is not None and panel.days[-1] in panel.estimated)}

    def official_to(self) -> str | None:
        try:
            return self.feed.official_to().isoformat()
        except NoData:
            return None

    def claude_state(self) -> dict:
        return claude.state(self.config.get("claude") or {})

    def integrity(self) -> dict:
        """Checked again only when something was written, so the status can ask every minute."""
        try:
            book = self.ledger.read()
        except JournalError as error:
            return {"state": "problem", "records": None, "text": str(error)}
        return {"state": "ok", "records": sum(map(len, book.values())), "text": "Unaltered"}

    def loading(self) -> bool:
        """True after a restart, while the prices of recorded trades are still being read. Their exposure is unknown then, not zero."""
        try:
            return self.feed.loaded is None and bool(self.ledger.read()["signal"])
        except JournalError:
            return True

    def exposure(self, origin: str) -> dict | None:
        """Holdings of one paper account as the risk engine sees them, without asking for new prices."""
        panel = self.feed.loaded
        try:
            if panel is None or "start" not in self.ledger.read()["account"]:
                return None
        except JournalError:
            return None
        account = self.account(origin, panel)
        account["var"], account["tail"] = self._tail(account["positions"], panel)
        return account

    def events(self, most: int = 12) -> list[dict]:
        """What happened lately, for the bell: scans with signals, purchases and sales. Newest first."""
        try:
            book = self.ledger.read()
        except JournalError:
            return []
        out = []
        for day, scan in book["scan"].items():
            if count := sum(scan["signals"].values()):
                out.append({"id": f"scan:{day}", "at": scan["_at"].isoformat(), "text": f"{count} new signal{'s' if count > 1 else ''}", "detail": f"After the close on {day}"})
        for key, entry in book["entry"].items():
            signal = book["signal"][key]
            if signal["quantity"]:
                text = f"Paper purchase: {signal['symbol']}" if entry["price"] else f"Not bought: {signal['symbol']}"
                out.append({"id": f"entry:{key}", "at": entry["_at"].isoformat(), "text": text, "detail": entry["reason"] or f"₹{entry['price']:,.2f} at the open on {entry['day']}", "signal": key})
        for key, end in book["exit"].items():
            signal = book["signal"][key]
            if signal["quantity"]:
                out.append({"id": f"exit:{key}", "at": end["_at"].isoformat(), "text": f"Paper sale: {signal['symbol']}, {end['money']['net'] / end['money']['invested'] if end.get('money') else end['net']:+.1%} after costs", "detail": f"{simulate.REASONS[end['reason']]}, {end['day']}", "signal": key})
        return sorted(out, key=lambda e: e["at"], reverse=True)[:most]

    def next_scan(self, now: datetime) -> datetime:
        day = now.date() if now.time() < READY else now.date() + timedelta(days=1)
        while not clock.is_session(day):
            day += timedelta(days=1)
        return datetime.combine(day, READY, IST)

    def keep_running(self, every: int = 300) -> None:
        """Start the background job. It does nothing until a new session's prices are due."""
        watch = Watch(self)

        def work() -> None:
            while True:  # the beat shows the supervisor that this job isn't stuck
                self.state["beat"] = awake()
                result = self.run()
                self.state["beat"] = awake()
                try:
                    watch.look()
                except Exception:  # the watch must never end the daily scans
                    logger.exception("Backup and alerts failed")
                threading.Event().wait(every * 3 if result.get("problem") else every)
        threading.Thread(target=work, daemon=True, name="signals-desk").start()

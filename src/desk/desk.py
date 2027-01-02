"""
The signals desk: scans the market after each close, records every signal, runs the paper trades and measures them.

- A signal counts only if it was recorded before the market open at which it would be bought. Otherwise it is `missed`.
- Every signal is followed to its end, also when the risk engine refused it. Only accepted ones use paper money.
- The automatic and the manual account are separate. Both must pass PortfolioRiskGuard, with the limits of config.yaml.
- Nothing here knows a broker.
"""

from __future__ import annotations

import logging
import math
import threading
from collections import Counter
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd

from src.dashboard.terminal import clock
from src.dashboard.terminal.nse import NoData
from src.experiment.journal import JournalError
from src.risk.india_charges import IST, delivery_charges
from src.risk.kelly import PortfolioRiskGuard
from src.desk import claude, measure, rules, simulate
from src.desk.ledger import Ledger
from src.desk.prices import Feed, Panel, first_open

logger = logging.getLogger(__name__)

READY = time(18, 0)          # when the day's prices are expected to be final
OPENS = time(9, 15)
RISK = 0.5                   # percent of the account lost if the stop holds
JUMP = 0.25                  # a daily move this large is usually a missing split or demerger
AUTO, MANUAL = "auto", "manual"


class Refused(ValueError):
    """Something a person asked for can't be done. The text explains why."""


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
                        ("Daily drawdown", "The day's loss limit was reached"), ("Portfolio VaR", "Would make a likely bad day too large"), ("Portfolio CVaR", "Would make the worst days too large")):
        if reason.startswith(start):
            return text
    return reason


class Desk:
    def __init__(self, feed: Feed, ledger: Ledger | None = None, config: dict | None = None, now=None, names=None):
        self.feed, self.ledger, self.config = feed, ledger or Ledger(), config or {}
        self.now = now or (lambda: datetime.now(IST))
        self.names = names or (lambda: {})
        self._busy = threading.Lock()
        self.state: dict = {"running": False, "last_try": None, "problem": None}

    # ---- set up --------------------------------------------------------------------------------------------

    @property
    def limits(self) -> dict:
        return self.config.get("risk") or {}

    def start(self, now: datetime) -> dict:
        """The starting money and the rules are recorded before the first signal."""
        book = self.ledger.read()
        if "start" not in book["account"]:
            self.ledger.add("account", "start", {"capital": self.capital(), "risk_percent": RISK, "limits": self.limits, "gate": measure.GATE}, now)
        for rule in rules.STRATEGIES.values():
            self.ledger.add("rules", f"{rule.id}@{rules.VERSION}", rules.definition(rule), now)
        return self.ledger.read()

    # ---- the daily run -------------------------------------------------------------------------------------

    def run(self, again: bool = False) -> dict:
        """Catch up to the newest finished session. Safe to call at any time and as often as wanted."""
        if not self._busy.acquire(blocking=False):
            return {**self.state, "message": "A scan is already running"}
        now = self.now().astimezone(IST)
        self.state |= {"running": True, "last_try": now.isoformat(timespec="seconds")}
        try:
            message = self._run(now, again)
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
            level = lambda name, scale=scale, signal=signal: None if signal.get(name) is None else signal[name] * scale  # noqa: E731
            if entry is None:
                price, why = simulate.enter(bars.iloc[0].to_numpy(), level("stop") or 0.0, level("limit"))
                entry = {"price": None if price is None else round(price / scale, 4), "day": first.isoformat(), "reason": why}
                self.ledger.add("entry", signal["id"], entry, now)
            if entry["price"] is None:
                continue
            asked = book["close_request"].get(signal["id"])
            leave = None if asked is None else int((bars.index < pd.Timestamp(asked["sell_on"])).sum())
            end = simulate.follow(bars.to_numpy(), entry["price"] * scale, level("stop"), level("target"), signal["hold"], leave)
            if end["closed"]:
                self.ledger.add("exit", signal["id"], self._exit(signal, entry, end, bars, panel, scale), now)
        self.state["settled"] = through.isoformat()

    @staticmethod
    def _scale(signal: dict, panel: Panel) -> float:
        """A split or bonus after the signal changes all its prices by one ratio. Smaller differences are only corrected closes."""
        stamp = pd.Timestamp(signal["day"])
        now = panel.prices["close"][signal["symbol"]].get(stamp)
        ratio = now / signal["close"] if now and math.isfinite(now) else 1.0
        return float(ratio) if abs(ratio - 1) > 0.08 else 1.0

    def _market(self, panel: Panel, first: pd.Timestamp, last: pd.Timestamp, at_open: bool) -> float | None:
        """The average of the studied shares over the same days: the fair comparison for a trade."""
        start, end = panel.prices["open"].loc[first], panel.prices["open" if at_open else "close"].loc[last]
        found = (end / start - 1).dropna()
        return float(found.mean()) if len(found) else None

    def _exit(self, signal: dict, entry: dict, end: dict, bars: pd.DataFrame, panel: Panel, scale: float) -> dict:
        day, price, paid = bars.index[end["row"]], end["price"] / scale, end["dividends"] / scale
        result = simulate.percent_result(entry["price"], price, paid, day.date())
        risk = 1 - signal["stop"] / entry["price"] if signal.get("stop") else None
        market = self._market(panel, bars.index[0], day, end["at_open"])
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
        return {"equity": equity, "day": 100 * (equity / before - 1), "positions": positions, "line": line}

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
        allowed, reason = PortfolioRiskGuard(self.limits).check_all(SimpleNamespace(**new), account["positions"], account["day"], var, tail, price_history=history)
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

    def open_trade(self, symbol: str, stop: float | None, target: float | None, hold: int | None, risk: float, note: str = "") -> dict:
        """Record a person's paper trade. It is bought at the next open and can't be dated back. Refused ones are recorded too."""
        found, now = self.preview(symbol, stop, target, hold, risk), self.now().astimezone(IST)
        key = f"{now:%Y-%m-%dT%H:%M:%S}:manual:{symbol}"
        row = {k: found[k] for k in ("symbol", "close", "stop", "target", "hold", "close_estimated", "day", "enter_on")}
        row |= {"id": key, "origin": MANUAL, "strategy": MANUAL, "version": 0, "place": 1, "limit": None, "atr": None, "late": False, "evidence": [], "note": note.strip()[:500],
                "decision": "accepted" if found["allowed"] else "rejected", "reason": found["reason"], "quantity": found["quantity"] if found["allowed"] else 0}
        self.ledger.add("signal", key, row, now)
        return {"id": key, "accepted": found["allowed"], "reason": found["reason"]}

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
        """Trades that count as evidence: recorded in time and ended. Each counts the same, without the fee that depends on its size."""
        return [{**r, **r["equal"], "reason": r["exit_reason"], "month": r["enter_on"][:7]} for r in rows if r["status"] == "closed" and r["trade"] != "missed"]

    def summary(self, benchmark: list | None = None) -> dict:
        """Everything the workspace needs in one answer."""
        book, panel, now = self.ledger.read(), self.feed.loaded, self.now().astimezone(IST)
        rows = self.rows(panel)
        finished = self.finished(rows)
        automatic = [r for r in finished if r["origin"] == AUTO]
        kinds = {}
        for name, rule in rules.STRATEGIES.items():
            mine = measure.summarise([r for r in automatic if r["strategy"] == name])
            kinds[name] = {"rule": rules.definition(rule), "forward": mine, "gate": measure.gate(mine), "signals": sum(r["strategy"] == name for r in rows)}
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
        return {"now": now.isoformat(), "rows": rows, "strategies": kinds, "accounts": accounts, "scans": scans[:60], "since": since, "state": {k: self.state.get(k) for k in ("running", "last_try", "problem")},
                "integrity": self.ledger.integrity(), "finished": measure.summarise(automatic), "claude": {**claude.state(self.config.get("claude") or {}), "waiting": len(self.waiting()), "score": claude.score(finished)},
                "brief": max(briefs, key=lambda b: b["at"]) if briefs else None, "gate": measure.GATE, "limits": self.limits, "next_scan": self.next_scan(now).isoformat(),
                "benchmark": [p for p in benchmark or [] if since and p[0] >= since], "slippage": simulate.SLIPPAGE, "risk_percent": RISK,
                "prices_to": panel.days[-1].date().isoformat() if panel is not None else None, "estimated": bool(panel is not None and panel.days[-1] in panel.estimated)}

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
        if panel is None or "start" not in self.ledger.read()["account"]:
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
        def work() -> None:
            while True:
                result = self.run()
                threading.Event().wait(every * 3 if result.get("problem") else every)
        threading.Thread(target=work, daemon=True, name="signals-desk").start()

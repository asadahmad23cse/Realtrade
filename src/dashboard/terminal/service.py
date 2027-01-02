"""Puts together what each terminal page shows. Reads only: nothing here can trade, register or change a limit."""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from research import results_drift as experiment
from src.dashboard import experiment_status
from src.dashboard.terminal import clock, quant
from src.dashboard.terminal.nse import NoData, Nse
from src.dashboard.terminal.yahoo import INDICES, SECTORS, Yahoo, newest
from src.execution.broker import LIVE_TRADING_ENABLED
from src.experiment.journal import JournalError
from src.experiment.results_drift import DESIGN
from src.research import experiment_log
from src.risk.india_charges import IST, delivery_charges
from src.risk.kelly import PortfolioRiskGuard

NO_TRADES = "No paper trades yet"
MISSING_PAPER = [
    ("Cash and settlement", "The account tracks percentages. It doesn't keep a rupee cash balance or next-day settlement."),
    ("Manual paper orders", "Trades can only come from the signal engine, which has no validated rule to run."),
    ("Partial fills", "The simulator can model them, but the paper account doesn't store them."),
    ("Comparison with Nifty 500", "Needs daily account values. They start with the first trade."),
]
MARKET_TEST = Path("research_log/console_signal.json")  # written by research/console_signal.py
FAMILIES = {
    "india_selection": ("Indian share selection rules", "Failed", "No rule beat both benchmarks after costs in 2020-2026."),
    "india_selection_plan": ("Plan for the share selection test", "Plan", "Written before the final years were opened."),
    "model_scope": ("One model per share or one shared model", "Failed", "Neither ranked shares reliably."),
    "console_signal": ("Quant terminal signal, all shares", "Failed", "Shares marked BUY did not beat the other shares by enough."),
    "btc_single_input": ("Bitcoin inputs, one at a time", "Failed", "None stayed significant after counting every trial."),
    "btc_walk_forward": ("Bitcoin models, walk-forward", "Failed", "No model made money after costs."),
}
# What the journal page may show of each kind of record. Reactions, strong or weak groups, scores and returns are
# deliberately absent: with a company's name beside them, anyone could look up the price and defeat the blinding.
JOURNAL_TEXT = {
    "registration": lambda key, row: ("Experiment registered", "Rules, code and simulation locked"),
    "universe": lambda key, row: (f"Company list fixed for {key}", f"{len(row['companies'])} companies"),
    "event": lambda key, row: ("Results recorded", f"Published {row['published_at']}"),
    "decision": lambda key, row: ("Decision locked", {"ok": "On time", "late": "Late, excluded"}.get(row["status"], "Price data incomplete")),
    "score": lambda key, row: ("Claude score locked", "Hidden until a decision point"),
    "pick": lambda key, row: ("Claude pick locked", "Hidden until a decision point"),
    "outcome": lambda key, row: ("Trade finished", "Return hidden until a decision point"),
    "season": lambda key, row: (f"Season {key} closed", "Enough evidence" if row["enough_evidence"] else "Too little evidence"),
    "verdict": lambda key, row: (f"Decision after {key} seasons", row["decision"]),
    "amendment": lambda key, row: ("Code amended", row["reason"]),
    "correction": lambda key, row: ("Corporate action reviewed", "Recorded by a person"),
}


class Terminal:
    def __init__(self, nse: Nse | None = None, yahoo: Yahoo | None = None, now=None, journal: Path | None = None, heads: Path | None = None,
                 log: Path | None = None):
        self.nse, self.yahoo = nse or Nse(), yahoo or Yahoo()
        self.now = now or (lambda: datetime.now(IST))
        self._journal, self._heads, self._log = journal, heads, log
        self.store = self.portfolio_tracker = None
        self.config: dict = {}
        self._studies: dict = {}

    @property
    def journal(self) -> Path:
        return self._journal or experiment.JOURNAL

    def connect(self, store, portfolio, config: dict) -> None:
        self.store, self.portfolio_tracker, self.config = store, portfolio, config

    def names(self) -> dict[str, str]:
        listed = (self.config.get("watchlist") or {}).get("indian_stocks") or []
        names = {s["yf_ticker"].removesuffix(".NS"): s["name"] for s in listed}
        return names | {"ETERNAL": "Eternal (formerly Zomato)", "UNITDSPR": "United Spirits"}

    # ---- status and overview -------------------------------------------------------------------------------

    def status(self) -> dict:
        now = self.now()
        sources = self.sources()
        return {"now": now.isoformat(), "market": clock.market(now), "mode": "paper", "live_trading": LIVE_TRADING_ENABLED,
                "sources": sources, "alerts": self.alerts(sources), "next_action": self.routine()["next"]}

    def sources(self) -> list[dict]:
        now, yahoo = self.now(), self.yahoo
        prices = yahoo._kept.get(("indices",), (0, {}))[1].get("values", {})
        # Nobody has asked Yahoo yet: that isn't missing data. Once asked, an empty answer is.
        asked = ("indices",) in yahoo._kept
        yahoo_state = clock.freshness(newest(prices), now, moving=True) if asked else {"state": "off", "label": "Not loaded yet", "behind": None}
        day = self.nse.newest()
        has_files = bool(self.nse._files())
        nse_state = clock.freshness(day, now) if day else {"state": "loading" if has_files else "unavailable", "label": "Loading" if has_files else "No files", "behind": None}
        found = experiment_status._load(experiment_status.UPSTOX_CHECK)
        return [
            {"id": "nse", "name": "NSE daily files", "use": "Scanner, daily charts, breadth, corporate actions", **nse_state, "date": day.isoformat() if day else None,
             "note": "Saved files. Automatic updates are off: NSE's terms need written permission first."},
            {"id": "yahoo", "name": "Yahoo Finance", "use": "Indices, intraday charts, company profiles", **yahoo_state,
             "date": newest(prices).isoformat() if prices else None, "last_success": yahoo.last_success.isoformat(timespec="seconds") if yahoo.last_success else None,
             "error": yahoo.last_error, "note": "Unofficial and delayed. Never used by the experiment."},
            {"id": "upstox", "name": "Upstox", "use": "The experiment's prices and corporate actions", "state": "off" if not found else "checked",
             "label": "Not connected" if not found else f"Checked {found['checked_at'][:10]}", "date": None,
             "note": "Needs your read-only token and your approval. It can't place orders."},
            {"id": "results", "name": "Results announcements", "use": "Exact publication times for the experiment", "state": "off", "label": "No source", "date": None,
             "note": "Needs a licensed feed, or times you copy by hand from the exchange."},
            {"id": "claude", "name": "Claude", "use": "Scoring filings", "state": "off", "label": "Not connected", "date": None,
             "note": "You copy a prompt into Claude and save its answer as a file."},
        ]

    def alerts(self, sources: list[dict]) -> list[dict]:
        found = []
        for source in sources:
            if source["state"] == "stale":
                found.append({"level": "warning", "text": f"{source['name']}: {source['label']}", "detail": f"Newest day {source['date']}. {source['use']} use it.", "page": "system"})
            elif source["state"] == "unavailable" and source["id"] in ("nse",):
                found.append({"level": "critical", "text": f"{source['name']}: {source['label']}", "detail": source["note"], "page": "system"})
            if source.get("error") and not source.get("last_success"):
                found.append({"level": "warning", "text": f"{source['name']} isn't answering", "detail": source["error"]["message"], "page": "system"})
        study = self.experiment()
        if study["state"] == "problem":
            found.append({"level": "critical", "text": "Results experiment stopped", "detail": study["message"], "page": "experiment"})
        review = [k for s in study["seasons"] for k in s["needs_review"]]
        if review:
            found.append({"level": "warning", "text": f"{len(review)} result{'s' if len(review) > 1 else ''} need your review", "detail": ", ".join(review), "page": "experiment"})
        if not clock.market(self.now())["calendar_known"]:
            found.append({"level": "critical", "text": "This year's NSE holidays are missing", "detail": "Add them to src/experiment/nse_holidays.json", "page": "system"})
        return found

    def routine(self) -> dict:
        """What a person must do, and when. Before registration that is the remaining setup."""
        now, study = self.now().astimezone(IST), self.experiment()
        if study["state"] == "not registered":
            left = [r for r in study["readiness"] if r["status"] != "done"]
            return {"running": False, "items": left, "next": {"text": left[0]["item"] if left else "Register the experiment", "when": None, "page": "experiment"}}
        session = clock.is_session(now.date())
        items = [
            {"item": "Process yesterday's results", "when": "08:00-09:10", "command": "python research/results_drift.py daily", "today": session},
            {"item": "Record today's results", "when": "After 18:30", "command": "python research/results_drift.py events results.csv", "today": session},
            {"item": "Record Claude's scores", "when": "Before 09:00 next session", "command": "python research/results_drift.py scores scores.json", "today": session},
            {"item": "Check what is waiting", "when": "After the morning run", "command": "python research/results_drift.py report", "today": session},
            {"item": "Back up the journal and push its fingerprint", "when": "Weekly, Saturday", "command": "git add research_log/results_drift_heads.txt", "today": now.weekday() == 5},
        ]
        if study["state"] == "ended":
            return {"running": False, "items": [], "next": {"text": "Experiment finished", "when": None, "page": "experiment"}}
        morning = now.replace(hour=8, minute=0, second=0, microsecond=0)
        evening = now.replace(hour=18, minute=30, second=0, microsecond=0)
        if session and now < morning + timedelta(minutes=70):
            step = {"text": items[0]["item"], "when": morning.isoformat()}
        elif session and now < evening + timedelta(hours=3):
            step = {"text": items[1]["item"], "when": evening.isoformat()}
        else:
            day = now.date() + timedelta(days=1)
            while not clock.is_session(day):
                day += timedelta(days=1)
            step = {"text": items[0]["item"], "when": datetime(day.year, day.month, day.day, 8, tzinfo=IST).isoformat()}
        return {"running": True, "items": items, "next": {**step, "page": "system"}}

    def indices(self) -> dict:
        now = self.now()
        active = clock.market(now)["phase"] not in ("closed", "post-close")
        answer = self.yahoo.indices(60 if active else 900)
        if "error" in answer:
            return {"indices": [], "sectors": [], "error": answer["error"]}
        rows = [{"id": k, **v, "fresh": clock.freshness(date.fromisoformat(v["date"]), now, moving=True)} for k, v in answer["values"].items()]
        return {"indices": [r for r in rows if r["id"] in INDICES], "sectors": sorted((r for r in rows if r["id"] in SECTORS), key=lambda r: -r["change"]),
                "error": None, "old_answer": answer.get("old_answer", False)}

    def overview(self) -> dict:
        now = self.now()
        loaded = self.nse.load()
        rows = [r for r in self.nse.rows(self.names()) if r["studied"] and r["change"] is not None]
        keep = ("symbol", "name", "close", "change", "relative_volume", "flags")
        movers = sorted(rows, key=lambda r: r["change"])
        busy = sorted((r for r in rows if r["relative_volume"]), key=lambda r: -r["relative_volume"])
        short = lambda items: [{k: r[k] for k in keep} for r in items[:6]]  # noqa: E731
        return {"date": loaded["date"].isoformat(), "fresh": clock.freshness(loaded["date"], now), "breadth": self.nse.breadth(),
                "gainers": short(movers[::-1]), "losers": short(movers), "active": short(busy),
                "coming": self.nse.coming_actions(now.astimezone(IST).date(), {r["symbol"] for r in rows})[:12],
                "portfolio": self.portfolio(), "experiment": self.experiment(), "routine": self.routine()}

    # ---- shares --------------------------------------------------------------------------------------------

    def scanner(self) -> dict:
        loaded = self.nse.load()
        return {"date": loaded["date"].isoformat(), "fresh": clock.freshness(loaded["date"], self.now()), "rows": self.nse.rows(self.names()),
                "notice": "No trading rule has passed testing, so nothing here is a recommendation."}

    def candles(self, symbol: str, frame: str) -> dict:
        now = self.now()
        if frame in ("1D", "1W"):
            loaded = self.nse.load()
            bars = self.nse.candles(symbol, weekly=frame == "1W")
            return {"symbol": symbol, "frame": frame, "candles": bars, "source": "NSE daily files, adjusted for splits and bonuses",
                    "fresh": clock.freshness(loaded["date"], now), "date": loaded["date"].isoformat(), "actions": self.nse.company_actions(symbol), "error": None}
        answer = self.yahoo.candles(symbol, frame)
        if "error" in answer:
            return {"symbol": symbol, "frame": frame, "candles": [], "source": "Yahoo Finance", "fresh": clock.freshness(None, now), "actions": [],
                    "error": answer["error"]}
        return {"symbol": symbol, "frame": frame, "candles": answer["candles"], "source": "Yahoo Finance, unofficial", "actions": [], "error": None,
                "fresh": clock.freshness(date.fromisoformat(answer["date"]), now, moving=True), "date": answer["date"], "last": answer["last"]}

    def _once(self, kind: str, symbol: str, extra, make):
        """Keep the calculations of the newest day, which can't change until a new file arrives."""
        key = (self.nse.load()["date"], kind, symbol, extra)
        if key not in self._studies:
            if len(self._studies) > 300:
                self._studies.clear()
            self._studies[key] = make()
        return self._studies[key]

    def quant(self, symbol: str) -> dict:
        """Signal, statistics, levels and backtests of one share, from the daily files."""
        loaded = self.nse.load()
        bars = self.nse.candles(symbol)
        index = self.yahoo.benchmark().get("line")
        made = self._once("study", symbol, bool(index), lambda: quant.study(quant.bars_from(bars), index))
        tested = json.loads(MARKET_TEST.read_text(encoding="utf-8")) if MARKET_TEST.exists() else None
        return {"symbol": symbol, "date": loaded["date"].isoformat(), "fresh": clock.freshness(loaded["date"], self.now()), "flags": self.nse.row(symbol)["flags"],
                "market_test": tested, **made}

    def indicators(self, symbol: str, frame: str) -> dict:
        found = self.candles(symbol, frame)
        if not found["candles"]:
            raise NoData(found["error"] or f"No {frame} prices for {symbol}")
        return {"symbol": symbol, "frame": frame, "source": found["source"], "fresh": found["fresh"], "date": found["date"],
                **quant.indicators(quant.bars_from(found["candles"]))}

    def signals(self, symbols: list[str]) -> dict:
        """The model's latest signal and 30 closes, for the list of shares. No signal when there is too little history."""
        def one(symbol: str) -> str | None:
            try:
                history = quant.signal_history(quant.features(quant.bars_from(self.nse.candles(symbol)), quant.MIN_SIGNAL))
            except (NoData, ValueError):
                return None
            return None if math.isnan(history["score"].iloc[-1]) else ("SELL", "HOLD", "BUY")[int(history["side"].iloc[-1]) + 1]
        def closes(symbol: str) -> list[float]:
            try:
                return [bar[4] for bar in self.nse.candles(symbol)[-30:]]
            except NoData:
                return []
        return {"signals": {s: self._once("signal", s, None, lambda s=s: one(s)) for s in symbols},
                "recent": {s: self._once("recent", s, None, lambda s=s: closes(s)) for s in symbols}}

    def company(self, symbol: str) -> dict:
        loaded = self.nse.load()
        row = self.nse.row(symbol)
        return {**row, "name": self.names().get(symbol, ""), "date": loaded["date"].isoformat(), "fresh": clock.freshness(loaded["date"], self.now()),
                "actions": self.nse.company_actions(symbol), "paper": [t for t in self.paper_history() if t["asset"].removesuffix(".NS") == symbol]}

    # ---- paper account and risk ----------------------------------------------------------------------------

    def paper_history(self) -> list[dict]:
        if self.store is None:
            return []
        keep = ("signal_id", "timestamp", "asset", "signal", "entry_price", "close_price", "stop_loss", "take_profit", "position_size_pct", "outcome", "pnl_pct")
        return [{k: s.get(k) for k in keep} for s in self.store.get_recent_signals(limit=500) if s.get("asset_class") == "indian_stock" and s.get("signal") != "HOLD"]

    def portfolio(self) -> dict:
        """Without a single trade, ratios and returns are unknown, not zero."""
        tracker = self.portfolio_tracker
        if tracker is None:
            return {"connected": False, "message": "The paper account isn't loaded", "missing": MISSING_PAPER, "positions": [], "orders": [], "trades": []}
        metrics, trades = tracker.get_metrics(), self.paper_history()
        traded = bool(trades) or metrics["open_positions"] > 0 or metrics["closed_trades"] > 0
        known = {k: metrics[k] if traded else None for k in ("total_return_pct", "daily_pnl_pct", "unrealized_pnl_pct", "current_drawdown_pct")}
        closed = metrics["closed_trades"] >= 1
        enough = len(tracker.daily_returns) >= 60 and closed
        positions = tracker.get_open_positions_list()
        return {"connected": True, "traded": traded, "message": None if traded else NO_TRADES, "starting_capital": tracker.initial_capital,
                "value": metrics["equity"], "invested_pct": sum(p["position_size_pct"] for p in positions), "open_positions": metrics["open_positions"],
                "closed_trades": metrics["closed_trades"], **known, "win_rate": metrics["win_rate"] if closed else None,
                "profit_factor": metrics["profit_factor"] if closed else None, "sharpe": metrics["sharpe"] if enough else None,
                "max_drawdown_pct": metrics["max_drawdown_pct"] if traded else None, "equity_curve": metrics["equity_curve"] if traded else [],
                "positions": positions, "trades": trades, "orders": self.store.get_recent_orders(limit=200) if self.store else [], "missing": MISSING_PAPER}

    def limits(self) -> dict:
        return self.config.get("risk") or {}

    def risk(self) -> dict:
        account, limits = self.portfolio(), self.limits()
        positions = account["positions"]
        largest = max((p["position_size_pct"] for p in positions), default=0.0)
        daily = -(account.get("daily_pnl_pct") or 0.0)

        def row(name, current, limit, unit, meaning):
            used = current / limit if limit and current is not None else None
            state = "unknown" if used is None else "breached" if used >= 1 else "near" if used >= 0.8 else "ok"
            return {"name": name, "current": current, "limit": limit, "unit": unit, "used": used, "state": state, "meaning": meaning}
        return {
            "connected": account["connected"], "traded": account.get("traded", False),
            "limits": [
                row("Loss today", max(daily, 0.0) + 0.0, limits.get("max_daily_drawdown_pct"), "%", "At this loss, no new position opens that day."),
                row("Open positions", len(positions), limits.get("max_open_positions"), "", "More positions are refused."),
                row("Largest position", largest, limits.get("max_position_size_pct"), "%", "No single share can take more of the account."),
                row("Total in Indian shares", sum(p["position_size_pct"] for p in positions), limits.get("max_indian_exposure_pct"), "%", "The rest stays in cash."),
                row("Likely worst day (95%)", None, limits.get("var_limit_pct"), "%", "Needs at least 60 days of account history."),
            ],
            "rules": [f"Shares that move together (correlation above {limits.get('correlation_threshold')}) can't both be held.",
                      "A second position in the same share is refused.", "These limits come from config.yaml. This page can't change them."],
            "stop": {"engaged": not LIVE_TRADING_ENABLED, "text": "Real orders are blocked in code" if not LIVE_TRADING_ENABLED else "Real orders are possible"},
            "reconciliation": self.store.get_recent_reconciliation_events(limit=50) if self.store else [],
            "concentration": "No licensed sector list is connected, so sector exposure can't be measured.",
        }

    def plan(self, symbol: str, capital: float, entry: float, stop: float, risk_pct: float) -> dict:
        """
        Size and cost of an imagined trade, tested against the account's real limits. It places nothing.

        Shares are whole. The size is the smaller of what the accepted loss allows and what the position limit allows.
        """
        if not all(map(math.isfinite, (capital, entry, stop, risk_pct))) or min(capital, entry, stop, risk_pct) <= 0:
            raise ValueError("Enter numbers above zero")
        if stop >= entry:
            raise ValueError("The stop must be below the entry price")
        if risk_pct > 100:
            raise ValueError("Accepted loss can't be more than 100%")
        row, cap, day = self.nse.row(symbol), self.limits().get("max_position_size_pct"), self.now().astimezone(IST).date()
        slip = DESIGN["slippage"]
        loss_each = entry - stop
        by_loss = math.floor(capital * risk_pct / 100 / loss_each)
        by_limit = math.floor(capital * cap / 100 / entry) if cap else by_loss
        quantity = min(by_loss, by_limit)
        value = quantity * entry
        buy, sell = delivery_charges("BUY", value, day), delivery_charges("SELL", quantity * stop, day, demat_fee=quantity > 0)
        costs = buy.total + sell.total + slip * (value + quantity * stop)
        size_pct = 100 * value / capital
        signal = SimpleNamespace(asset=f"{symbol}.NS", asset_class="indian_stock", position_size_pct=size_pct)
        account = self.portfolio()
        allowed, reason = PortfolioRiskGuard(self.limits()).check_all(signal, account["positions"], account.get("daily_pnl_pct") or 0.0)
        share = value / row["turnover_median"] if row["turnover_median"] else None
        tests = [
            {"rule": "At least one share", "passed": quantity > 0, "detail": f"{quantity:,} shares, set by " + ("the accepted loss" if by_loss <= by_limit else f"the {cap:g}% position limit")},
            {"rule": "Account limits", "passed": allowed, "detail": "Within every limit" if allowed else reason},
            {"rule": "Easy to trade", "passed": share is not None and share < 0.01, "detail": "Unknown" if share is None else f"{share:.3%} of a normal day's value (limit 1%)"},
            {"rule": "Validated trading rule", "passed": False, "detail": "None has passed testing yet"},
        ]
        return {"symbol": symbol, "quantity": quantity, "value": value, "size_pct": size_pct, "loss_at_stop": quantity * loss_each + costs,
                "costs": costs, "charges": buy.total + sell.total, "slippage": costs - buy.total - sell.total,
                "break_even": entry * (1 + costs / value) if value else None, "tests": tests, "slippage_rate": slip}

    # ---- research ------------------------------------------------------------------------------------------

    def experiment(self) -> dict:
        out = experiment_status.status(self.journal, self._heads, self.now())
        rules = {k: DESIGN[k] for k in ("version", "universe_size", "holding_sessions", "futility_seasons", "decision_seasons", "maximum_seasons",
                                        "minimum_strong", "minimum_others", "minimum_strong_weeks", "minimum_reported_share")}
        return {**out, "rules": rules, "power": self.power()}

    @staticmethod
    def power() -> list[dict]:
        """How often the planned test would find an edge, in simulations. These are planning figures, not performance."""
        saved = experiment_status._load(experiment_status.POWER)
        if not saved:
            return []
        return [{"case": name, "by_4": r["pass_at_4"], "by_8": r["pass_by_8"]} for name, r in saved["results"].items()]

    def research(self) -> dict:
        rows = experiment_log.read(self._log) if self._log else experiment_log.read()
        families = []
        for name in dict.fromkeys(r["family"] for r in rows):
            mine = [r for r in rows if r["family"] == name]
            title, verdict, text = FAMILIES.get(name, (name, "Recorded", ""))
            families.append({"id": name, "title": title, "verdict": verdict, "text": text, "trials": len(mine),
                             "rows": [{"at": r["at"], "params": r["params"], "metrics": r["metrics"], "note": r["note"]} for r in mine]})
        return {"trials": len(rows), "families": families}

    def decisions(self, limit: int = 500) -> dict:
        """Newest first. The experiment's own records are shown without anything that hints at an outcome."""
        rows = []
        for family in self.research()["families"]:
            last = family["rows"][-1]
            rows.append({"at": last["at"], "kind": "Research", "subject": family["title"], "title": family["verdict"],
                         "detail": f"{family['trials']} trial{'s' if family['trials'] > 1 else ''}. {family['text']}"})
        for trade in self.paper_history():
            rows.append({"at": trade["timestamp"], "kind": "Paper trade", "subject": trade["asset"], "title": trade["signal"], "detail": trade["outcome"] or "Open"})
        state = "No experiment journal yet"
        if self.journal.exists():
            journal = experiment_status.ReadOnlyJournal(self.journal)
            try:
                experiment.check_history(journal, self._heads or experiment.HEADS)
                for kind, text in JOURNAL_TEXT.items():
                    for key, row in journal.read(kind).items():
                        title, detail = text(key, row)
                        rows.append({"at": row["_at"].isoformat(), "kind": "Experiment", "subject": key if kind != "registration" else "", "title": title, "detail": detail})
                state = "Unaltered"
            except JournalError as error:
                state = str(error)
        rows.sort(key=lambda r: r["at"], reverse=True)
        return {"rows": rows[:limit], "total": len(rows), "integrity": state}

    def assistant(self) -> dict:
        """The boundary a future Claude connection must keep to. Nothing is sent anywhere today."""
        return {"connected": False, "message": "Claude isn't connected. You copy a prompt into Claude yourself.",
                "may_not": ["Place orders", "Change risk limits", "Change a registered experiment", "See hidden results", "See broker details"],
                "sections": ["facts", "calculations", "statistics", "hypotheses", "interpretation", "contradicting", "missing"],
                "required": ["sources with publication times", "model", "date", "uncertainty"], "never_sent": "NSE and Upstox prices: their terms don't allow passing them on."}

    # ---- system --------------------------------------------------------------------------------------------

    def system(self) -> dict:
        study = self.experiment()
        events = self.store.get_recent_data_quality_events(limit=500) if self.store else []
        gaps = []
        loaded = self.nse._loaded
        if loaded:
            days = {d.date() for d in loaded["frame"].index.unique()}
            first = date(loaded["date"].year, 1, 1)
            gaps = [(first + timedelta(days=n)).isoformat() for n in range((loaded["date"] - first).days) if (first + timedelta(days=n)).weekday() < 5
                    and first + timedelta(days=n) not in days]
        journal = {"exists": self.journal.exists(), "integrity": self.decisions(limit=1)["integrity"],
                   "backup": "Nothing to back up yet" if not self.journal.exists() else "The app can't see backups. Copy data/experiment yourself each week."}
        return {"sources": self.sources(), "routine": self.routine(), "readiness": study["readiness"], "journal": journal,
                "files": {"years": [f.name[:4] for f in self.nse._files()], "companies": len(loaded["table"]) if loaded else None, "weekdays_without_data": gaps},
                "quality": {"events": len(events), "latest": events[0]["timestamp"] if events else None,
                            "text": "From the old signal engine" if events else "None recorded"},
                "jobs": "Nothing is scheduled. Each step is run by hand, on purpose."}


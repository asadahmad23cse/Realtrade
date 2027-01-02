"""The signals desk: no look-ahead, honest fills, a locked record and no way around the risk limits."""

import json
import math
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from src.desk import claude, measure, rules, simulate
from src.desk.desk import MANUAL, Desk, Refused, next_session
from src.desk.history import History
from src.desk.ledger import Ledger
from src.desk.prices import Official, Panel, wide
from src.desk.recover import Recovery
from src.experiment.journal import JournalError
from src.risk.india_charges import IST

LIMITS = {"max_daily_drawdown_pct": 5.0, "max_open_positions": 8, "max_position_size_pct": 5.0, "max_indian_exposure_pct": 40.0, "correlation_threshold": 0.7, "var_limit_pct": 3.0}
LAST = date(2026, 12, 31)
NAN = math.nan


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=IST)


def invented(days_after: int = 26, shares: int = 12) -> dict[str, pd.DataFrame]:
    """Shares that rise slowly with their own noise. S0 to S2 fall for two days up to 31 December, so they signal an uptrend pullback."""
    days = [d.date() for d in pd.bdate_range(end=LAST, periods=320)]
    day = LAST
    for _ in range(days_after):
        day = next_session(day)
        days.append(day)
    index, rng = pd.DatetimeIndex(days), np.random.default_rng(7)
    moves = 0.0015 + rng.normal(0, 0.008, (len(days), shares))
    moves[318:320, :3] = -0.045
    moves[310:318, :3] = 0.006
    close = pd.DataFrame(100 * np.exp(np.cumsum(moves, axis=0)), index, [f"S{n}" for n in range(shares)])
    opened = close.shift(1).fillna(100.0)
    out = {"open": opened, "high": np.maximum(opened, close) * 1.004, "low": np.minimum(opened, close) * 0.996, "close": close, "volume": close * 0 + 1e6, "turnover": close * 1e6}
    return out | {"dividend": close * 0.0, "suspect": close * 0.0}


class FakeFeed:
    """Invented prices, cut off at the day that is asked for, as a real feed would be."""

    def __init__(self, prices=None):
        self.prices, self.loaded, self.asked = prices or invented(), None, 0
        self.nse, self.nse_to, self.actions_to = None, date(2026, 12, 30), date(2027, 12, 31)  # NSE's own files: they end before the first signal

    def official_to(self) -> date:
        return self.nse_to

    def official(self) -> Official:
        part = {k: v.loc[:pd.Timestamp(self.nse_to)] for k, v in (self.nse or self.prices).items()}
        names = part["close"].stack().reset_index()
        return Official(History(part), pd.DataFrame({"symbol": names.iloc[:, 1].to_numpy(), "company": names.iloc[:, 1].to_numpy()}, index=pd.DatetimeIndex(names.iloc[:, 0])), self.actions_to)

    def table(self) -> pd.DataFrame:
        names = list(self.prices["close"].columns)
        return pd.DataFrame({"symbol": names, "isin": [f"INE{n}" for n in names], "turnover_rank": range(1, len(names) + 1), "series": "EQ", "suspect": False, "sessions": 320})

    def load(self, through, extra=frozenset(), again=False) -> Panel:
        self.asked += 1
        self.loaded = Panel({k: v.loc[:pd.Timestamp(through)] for k, v in self.prices.items()}, nse_to=through)
        return self.loaded


class DeskCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path, self.clock = Path(temp.name) / "signals.db", at("2026-12-31T18:30")
        Recovery(Ledger(self.path), [self.path.parent / "copies"], self.clock).begin("An invented record for this test")
        self.desk = self.build()

    def build(self, prices=None, **config) -> Desk:
        return Desk(FakeFeed(prices), Ledger(self.path), {"risk": LIMITS, **config}, now=lambda: self.clock)

    def rows(self, **want) -> list[dict]:
        return [r for r in self.desk.rows() if all(r[k] == v for k, v in want.items())]


class RuleTests(unittest.TestCase):
    def test_signals_never_use_later_prices(self) -> None:
        prices = invented()
        eligible, ends = prices["close"].notna(), pd.Series(True, prices["close"].index)
        every = rules.find(prices, eligible, ends)
        seen = 0
        for cut in (-1, -6, -26, -27):
            stamp = prices["close"].index[cut]
            part = {k: v.loc[:stamp] for k, v in prices.items()}
            found = rules.on_day(rules.find(part, eligible.loc[:stamp], ends.loc[:stamp]), stamp)
            self.assertEqual(found, rules.on_day(every, stamp))
            seen += len(found)
        self.assertGreater(seen, 10)

    def test_every_plan_has_its_stop_below_and_target_above(self) -> None:
        prices = invented()
        found = rules.find(prices, prices["close"].notna(), pd.Series(True, prices["close"].index))
        for plan in rules.on_day(found, pd.Timestamp(LAST)):
            self.assertLess(plan["stop"], plan["close"])
            self.assertGreater(plan["limit"], plan["close"])
            self.assertTrue(plan["target"] is None or plan["target"] > plan["close"])


class FillTests(unittest.TestCase):
    """Each row is one day: open, high, low, close, dividend."""

    def follow(self, *bars, stop=90.0, target=110.0, hold=5, leave=None) -> dict:
        return simulate.follow(np.array(bars, float), 100.0, stop, target, hold, leave)

    def test_purchases_that_could_not_happen_are_refused(self) -> None:
        self.assertEqual(simulate.enter(np.array([100, 102, 99, 101, 0.0]), 90.0, 103.0), (100.0, ""))
        for bar in ([104, 105, 103, 104, 0], [89, 95, 88, 92, 0], [NAN, NAN, NAN, NAN, 0], [100, 100, 100, 100, 0]):  # ran away, opened below the stop, no trade, locked at its limit
            price, reason = simulate.enter(np.array(bar, float), 90.0, 103.0)
            self.assertIsNone(price, bar)
            self.assertTrue(reason)

    def test_exits(self) -> None:
        quiet = (100, 104, 97, 101, 0)
        cases = [("stop", 90.0, [quiet, (99, 100, 89, 95, 0)]), ("gap", 80.0, [quiet, (80, 85, 79, 84, 0)]), ("target", 110.0, [quiet, (105, 111, 104, 108, 0)]),
                 ("stop", 90.0, [quiet, (100, 112, 89, 100, 0)])]  # both were touched: the worse one counts
        for reason, price, bars in cases:
            end = self.follow(*bars)
            self.assertEqual((end["closed"], end["reason"], end["price"]), (True, reason, price))
        end = self.follow(*[quiet] * 2, (102, 104, 101, 103, 0), hold=2)
        self.assertEqual((end["reason"], end["price"], end["sessions"]), ("time", 102.0, 2))
        self.assertFalse(self.follow(quiet, quiet)["closed"])

    def test_dividends_and_costs_are_counted(self) -> None:
        end = self.follow((100, 104, 97, 101, 9), (100, 104, 97, 101, 2))
        self.assertEqual(end["dividends"], 2)  # bought on an ex-date: that day's dividend belongs to the seller
        money = simulate.money_result(10, 100.0, 110.0, 0.0, date(2027, 1, 5))
        self.assertAlmostEqual(money["gross"], 100)
        self.assertAlmostEqual(money["net"], 100 - money["charges"] - money["slippage"])
        self.assertGreater(money["charges"], 15)  # includes the flat demat fee
        self.assertLess(simulate.percent_result(100.0, 100.0, 0.0, date(2027, 1, 5))["net"], -0.005)


class LifeTests(DeskCase):
    def scan(self) -> None:
        self.assertIsNone(self.desk.run()["problem"])

    def test_a_signal_lives_from_record_to_result(self) -> None:
        self.scan()
        taken = self.rows(trade="accepted")
        self.assertTrue(taken)
        self.assertEqual({r["strategy"] for r in self.rows()}, {"momentum", "pullback"})  # a month end, so both rules speak
        self.assertEqual({(r["status"], r["enter_on"], r["entry"]) for r in taken}, {("waiting", "2027-01-01", None)})
        before = self.desk.ledger.integrity()["records"]
        self.scan()
        self.assertEqual(self.desk.ledger.integrity()["records"], before)  # running again adds nothing
        day = LAST
        for _ in range(26):
            day = next_session(day)
            self.clock = datetime.combine(day, datetime.min.time(), IST) + timedelta(hours=18, minutes=5)
            self.scan()
        opened = self.desk.feed.prices["open"].loc["2027-01-01"]
        for row in self.rows(day="2026-12-31", trade="accepted"):
            self.assertIn(row["status"], ("closed", "expired"))
            if row["entry"]:
                self.assertAlmostEqual(row["entry"], opened[row["symbol"]], places=3)
                self.assertAlmostEqual(row["net"], row["money"]["net"] / row["money"]["invested"], places=6)  # the percentage and the rupees can't disagree
                self.assertLess(row["net"], row["gross"])
        account = self.desk.summary()["accounts"]["auto"]
        unsold = sum(r["money"]["net"] for r in self.rows(status="open", trade="accepted"))
        selling = sum(r["money"]["charges"] + r["money"]["slippage"] for r in self.rows(status="open", trade="accepted"))
        self.assertGreaterEqual(account["value"] + 1, account["capital"] + account["realised"] + unsold)
        self.assertLessEqual(account["value"], account["capital"] + account["realised"] + unsold + selling + 1)

    def test_a_signal_found_after_the_open_gets_no_money(self) -> None:
        self.clock = at("2027-01-01T11:00")
        self.scan()
        self.assertTrue(self.rows())
        self.assertEqual({(r["trade"], r["quantity"], r["money"] is None) for r in self.rows()}, {("missed", 0, True)})
        self.assertEqual(self.desk.waiting(), [])
        self.assertEqual(self.desk.finished(self.desk.rows()), [])  # never counts as evidence

    def test_unexplained_jump_gets_no_money(self) -> None:
        prices = invented()
        for name in ("open", "high", "low", "close"):
            prices[name].loc[prices[name].index[:200], "S0"] *= 2
        self.desk = self.build(prices)
        self.scan()
        for row in self.rows(symbol="S0"):
            self.assertEqual(row["trade"], "rejected")
        found = self.desk._decide({"symbol": "S0", "day": "2026-12-31", "limit": 100.0, "stop": 90.0}, {"equity": 1e5, "day": 0.0, "positions": []}, self.desk.feed.loaded)
        self.assertIn("price jump", found["reason"])

    def test_a_later_split_does_not_look_like_a_loss(self) -> None:
        self.scan()
        row = self.rows(trade="accepted")[0]
        prices = {k: v.copy() for k, v in self.desk.feed.prices.items()}
        for name in ("open", "high", "low", "close"):  # a 1-for-1 bonus: every older price is restated to half
            prices[name][row["symbol"]] /= 2
        self.desk, self.clock = self.build(prices), at("2027-01-01T18:30")
        self.scan()
        after = next(r for r in self.desk.rows() if r["id"] == row["id"])
        self.assertAlmostEqual(after["entry"], 2 * prices["open"].at[pd.Timestamp("2027-01-01"), row["symbol"]], places=1)
        self.assertGreater(after["net"], -0.1)

    def test_holdings_are_unknown_until_prices_are_read(self) -> None:
        self.assertFalse(self.desk.loading())  # nothing recorded yet
        self.scan()
        self.assertFalse(self.desk.loading())
        again = self.build()  # a restart
        self.assertTrue(again.loading())
        self.assertIsNone(again.exposure("auto"))
        again.run()
        self.assertEqual(len(again.exposure("auto")["positions"]), len(self.rows(trade="accepted")))

    def test_limits_hold(self) -> None:
        self.desk = self.build()
        self.desk.config["risk"] = {**LIMITS, "max_open_positions": 1}
        self.scan()
        self.assertEqual(len(self.rows(trade="accepted")), 1)
        for row in self.rows(trade="accepted"):
            self.assertLessEqual(row["quantity"] * row["limit"], 5_000)
            self.assertLessEqual(row["quantity"] * (row["limit"] - row["stop"]), 500.01)

    def test_own_paper_trades(self) -> None:
        self.scan()
        close = self.desk.preview("S5", None, None, None, 0.5)["close"]
        for stop, target in ((close * 1.1, None), (None, close * 0.9)):
            with self.assertRaises(Refused):
                self.desk.open_trade("S5", stop, target, None, 0.5)
        with self.assertRaises(Refused):
            self.desk.open_trade("NOPE", None, None, None, 0.5)
        first = self.desk.open_trade("S5", close * 0.9, None, None, 0.5, "my reason")
        self.assertTrue(first["accepted"])
        self.desk.close_trade(first["id"])  # cancelled before the open
        self.assertEqual(self.rows(id=first["id"])[0]["status"], "expired")
        self.clock = at("2026-12-31T19:00")
        second = self.desk.open_trade("S6", close * 0.5, None, None, 0.5)["id"]
        self.assertEqual(self.desk.summary()["accounts"][MANUAL]["waiting"], 1)
        self.clock = at("2027-01-01T18:30")
        self.scan()
        self.desk.close_trade(second)
        self.clock = at("2027-01-04T18:30")
        self.scan()
        sold = self.rows(id=second)[0]
        self.assertEqual((sold["status"], sold["exit_day"]), ("closed", "2027-01-04"))
        self.assertAlmostEqual(sold["exit"], self.desk.feed.prices["open"].at[pd.Timestamp("2027-01-04"), "S6"], places=3)
        for row in self.rows(origin="auto")[:1]:
            with self.assertRaises(Refused):  # a person can't pick which automatic trades to end
                self.desk.close_trade(row["id"])

    def test_changed_record_is_noticed(self) -> None:
        self.scan()
        self.assertEqual(self.desk.integrity()["state"], "ok")
        with self.assertRaises(JournalError):  # a rule can't change without a new version
            self.desk.ledger.add("rules", "breakout@1", {"hold": 99}, self.clock)
        with sqlite3.connect(self.path) as db:
            table = next(r[0] for r in db.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'"))
            for (name,) in db.execute("select name from sqlite_master where type='trigger'").fetchall():
                db.execute(f"drop trigger {name}")
            column = next(c[1] for c in db.execute(f"pragma table_info({table})") if "{" in str(db.execute(f"select {c[1]} from {table} limit 1").fetchone()[0]))
            db.execute(f"update {table} set {column} = replace({column}, 'accepted', 'rejected')")
        db.close()
        fresh = self.build()
        self.assertNotEqual(fresh.integrity()["state"], "ok")
        self.assertTrue(fresh.run()["problem"])


def ended(ahead, month: str, n: int = 1) -> list[dict]:
    return [{"net": 0.01, "r": 0.2, "ahead": a, "sessions": 5, "reason": "x", "worst": 0.0, "best": 0.0, "month": month} for a in (ahead if isinstance(ahead, list) else [ahead] * n)]


class GateTests(unittest.TestCase):
    def verdict(self, rows) -> bool:
        return all(g["passed"] for g in measure.gate(measure.summarise(rows)))

    def steady(self) -> list[dict]:
        rng = np.random.default_rng(2)
        return [r for m in range(1, 13) for r in ended(list(0.03 + rng.normal(0, 0.01, 9)), f"2027-{m:02}")]

    def test_a_steady_rule_passes(self) -> None:
        self.assertTrue(self.verdict(self.steady()))

    def test_only_valid_comparisons_count(self) -> None:
        rows = [r for m in range(1, 13) for r in ended(None, f"2027-{m:02}", 9)]
        for row, ahead in zip(rows[::9], (0.030, 0.031, 0.029)):  # 108 signals in 12 months, but only three comparisons
            row["ahead"] = ahead
        found = measure.summarise(rows)
        self.assertEqual((found["count"], found["compared"], found["compared_months"]), (108, 3, 3))
        self.assertGreater(found["t"], 3)
        self.assertFalse(self.verdict(rows))
        self.assertFalse(self.verdict([*self.steady()[:99], *ended(None, "2027-12", 50)]))

    def test_one_lucky_month_is_not_enough(self) -> None:
        rng = np.random.default_rng(1)
        rows = ended(list(0.05 + rng.normal(0, 0.01, 90)), "2027-01") + [r for m in range(2, 13) for r in ended(list(rng.normal(0, 0.01, 1)), f"2027-{m:02}")]
        self.assertGreater(measure.summarise(rows)["t"], 3)  # the t alone is fooled
        self.assertFalse(self.verdict(rows))


class HistoryTests(unittest.TestCase):
    """The one place where a trade and the average share are measured."""

    def setUp(self) -> None:
        self.prices = invented()
        self.day = self.prices["close"].index.get_loc(pd.Timestamp(LAST))

    def test_the_average_share_earns_its_dividends(self) -> None:
        start, last = self.day + 1, self.day + 5
        plain = History(self.prices).market(self.day, start, last, False)
        self.assertEqual(plain["market"], plain["market_prices_only"])
        for row, counted in ((start, False), (start + 1, True), (last, True), (last + 1, False)):  # bought on the ex-date: the seller gets it
            paid = {**self.prices, "dividend": self.prices["dividend"].copy()}
            paid["dividend"].iloc[row] = 2.0
            found = History(paid).market(self.day, start, last, True)
            expected = (2.0 / self.prices["open"].iloc[start]).mean() if counted else 0.0
            self.assertAlmostEqual(found["market"] - found["market_prices_only"], expected)

    def test_a_dividend_moves_a_trade_and_the_average_alike(self) -> None:
        """Every share goes ex 3 rupees on the same day: nobody gained or lost, so the comparison must not move."""
        prices = {k: v.copy() for k, v in self.prices.items()}
        row = self.day + 3
        for name in ("open", "high", "low", "close"):
            prices[name].iloc[row:] -= 3.0
        prices["dividend"].iloc[row] = 3.0
        before, after = (History(p).play(5, self.day, 1.0, None, None, 10)[1] for p in (self.prices, prices))
        self.assertAlmostEqual(before["ahead"], after["ahead"], places=3)
        self.assertGreater(abs((after["net"] - after["market_prices_only"]) - before["ahead"]), 0.02)  # what was wrong before

    def test_demergers_and_gone_shares(self) -> None:
        start, last = self.day + 1, self.day + 5
        prices = {k: v.copy() for k, v in self.prices.items()}
        for name in ("open", "high", "low", "close"):
            prices[name].iloc[start + 1:, 7] *= 0.5
        wrong = History(prices).market(self.day, start, last, True)
        prices["suspect"].iloc[start + 1, 7] = 1.0
        right = History(prices).market(self.day, start, last, True)
        self.assertEqual((wrong["shares"], right["shares"]), (12, 11))
        self.assertGreater(right["market"], wrong["market"] + 0.02)
        self.assertEqual(History(prices).play(7, self.day, 1.0, None, None, 10)[0], "demerger or unclear split")
        for name in ("open", "high", "low", "close"):
            prices[name].iloc[start + 1:, 8] = NAN  # stopped trading: its last price stays in the average, at the open as at the close
        self.assertEqual(History(prices).market(self.day, start, last, True)["shares"], 11)
        for name in ("open", "high", "low", "close"):
            prices[name].iloc[start:, :6] = NAN
        self.assertIsNone(History(prices).market(self.day, start, last, True)["market"])  # too few left for a fair comparison

    def test_quick_endings_wait_for_the_slow_ones(self) -> None:
        part = {k: v.iloc[:self.day + 8] for k, v in self.prices.items()}
        close = part["close"].iat[self.day, 5]
        self.assertEqual(History(part).play(5, self.day, close * 0.999, close * 1.001, None, 10)[0], "too recent")
        self.assertEqual(History(self.prices).play(5, self.day, close * 0.999, close * 1.001, None, 10)[0], "trade")

    def test_a_later_split_changes_no_old_signal(self) -> None:
        small = {k: v.copy() for k, v in self.prices.items()}
        for name in ("open", "high", "low", "close", "dividend"):
            small[name] = small[name] / 50  # 100 rupees then, 2 rupees in today's shares
        small["volume"] = small["volume"] * 50
        small["unit"] = small["close"] * 0 + 1 / 50
        old, new = History(self.prices), History(small)
        for name in rules.STRATEGIES:
            self.assertTrue(old.found[name]["hit"].equals(new.found[name]["hit"]), name)
        stamp = pd.Timestamp(LAST)
        for a, b in zip(rules.on_day(old.found, stamp), rules.on_day(new.found, stamp), strict=True):
            self.assertAlmostEqual(a["stop"] / a["close"], b["stop"] / b["close"], places=3)

    def test_a_misread_dividend_is_ignored(self) -> None:
        days = pd.bdate_range("2026-01-01", periods=3)
        frame = pd.DataFrame({"company": "A", "series": "EQ", "open": [100.0, 100, 60], "high": 101.0, "low": 50.0, "close": [100.0, 100, 60], "volume": 1.0, "turnover": 1.0,
                              "suspect": False, "split": 1.0, "dividend": [0.0, 75, 40]}, index=days)
        self.assertEqual(list(wide(frame)["dividend"]["A"]), [0.0, 0.0, 40.0])  # the price didn't fall for the first, and did for the second


class EvidenceTests(DeskCase):
    """Prices of the day are provisional. Only what NSE's files confirm can count for a rule."""

    lived: tuple[bytes, datetime] | None = None  # the record after 26 sessions, made once for all tests here

    def live(self, sessions: int = 26) -> None:
        load = self.desk.feed.load

        def estimated(*given, **more) -> Panel:
            panel = load(*given, **more)
            panel.estimated, panel.nse_to = {panel.days[-1]}, self.desk.feed.nse_to
            return panel
        self.desk.feed.load = estimated
        if EvidenceTests.lived:
            saved, self.clock = EvidenceTests.lived
            self.path.write_bytes(saved)
            self.assertIsNone(self.desk.run()["problem"])
            return
        self.assertIsNone(self.desk.run()["problem"])
        day = LAST
        for _ in range(sessions):
            day = next_session(day)
            self.clock = datetime.combine(day, datetime.min.time(), IST) + timedelta(hours=18, minutes=5)
            self.assertIsNone(self.desk.run()["problem"])
        EvidenceTests.lived = (self.path.read_bytes(), self.clock)

    def first(self) -> list[dict]:
        return self.rows(day="2026-12-31", origin="auto")

    def test_estimated_prices_are_never_evidence(self) -> None:
        self.live()
        found = self.desk.summary()
        self.assertTrue(any(r["trade"] == "accepted" and r["close_estimated"] for r in found["rows"]))
        self.assertGreater(found["finished"]["count"], 0)  # still shown, as provisional
        for kind in found["strategies"].values():
            self.assertEqual((kind["checked"]["count"], kind["gate"][0]["now"]), (0, 0))
        self.assertEqual({r["standing"] for r in self.first()}, {"provisional"})

    def test_nse_files_confirm_or_refuse_each_signal(self) -> None:
        self.live()
        before = {k: dict(v) for k, v in self.desk.ledger.read().items()}
        nse = {k: v.copy() for k, v in self.desk.feed.prices.items()}
        pulls = [r["symbol"] for r in self.first() if r["strategy"] == "pullback"]
        nse["close"].loc[pd.Timestamp(LAST), pulls[0]] *= 1.03  # NSE's close was 3% from the estimate
        later = pd.Timestamp("2027-01-05")
        nse["low"].loc[later, pulls[1]] = nse["low"].loc[later, pulls[1]] * 0.5  # at NSE's prices the stop was reached
        self.desk.feed.nse, self.desk.feed.nse_to = nse, self.desk.feed.loaded.days[-1].date()
        self.assertIsNone(self.desk.run()["problem"])
        rows = {(r["strategy"], r["symbol"]): r for r in self.first()}
        self.assertEqual(rows["pullback", pulls[0]]["standing"], "exploratory")
        stopped = rows["pullback", pulls[1]]
        self.assertEqual((stopped["standing"], stopped["check"]["result"]["reason"]), ("confirmed", "stop"))
        self.assertNotEqual(stopped["check"]["result"]["net"], stopped["net"])  # the record of the day stays as it was
        book = self.desk.ledger.read()
        for kind, records in before.items():
            self.assertEqual({k: book[kind][k] for k in records}, records)
        kind = self.desk.summary()["strategies"]["pullback"]
        self.assertEqual(kind["checked"]["count"], sum(r["standing"] == "confirmed" for r in self.rows(strategy="pullback")))
        self.assertTrue(any(c["day"] == "2026-12-31" and c["only_recorded"] >= 1 for c in book["day_check"].values()))
        count = self.desk.ledger.integrity()["records"]
        self.desk = self.desk.__class__(self.desk.feed, Ledger(self.path), self.desk.config, now=lambda: self.clock)
        self.desk.run()
        self.assertEqual(self.desk.ledger.integrity()["records"], count)  # checked once, for good

    def test_checks_wait_for_complete_files(self) -> None:
        self.live()
        feed = self.desk.feed
        last, gap = feed.loaded.days[-1].date(), pd.Timestamp("2027-01-05")
        whole = {k: v.copy() for k, v in feed.prices.items()}
        for nse, to, actions in ((whole, date(2027, 1, 8), last), (whole, last, date(2026, 12, 31)), ({k: v.drop(gap) for k, v in whole.items()}, last, last)):
            feed.nse, feed.nse_to, feed.actions_to = nse, to, actions  # too short, no newer corporate actions, a missing day
            self.desk.state.pop("confirmed_to", None)
            self.assertIsNone(self.desk.run()["problem"])
            self.assertEqual({r["standing"] for r in self.first()}, {"provisional"})
        special = {k: pd.concat([v, v.loc[["2027-01-08"]].set_axis([pd.Timestamp("2027-01-09")])]).sort_index() for k, v in whole.items()}
        feed.nse, feed.nse_to, feed.actions_to = special, last, last  # a Saturday session isn't in the calendar, and isn't a gap
        self.desk.state.pop("confirmed_to", None)
        self.assertIsNone(self.desk.run()["problem"])
        self.assertIn("confirmed", {r["standing"] for r in self.first()})

    def test_versions_never_share_results(self) -> None:
        self.live()
        self.desk.feed.nse_to = self.desk.feed.loaded.days[-1].date()
        self.desk.run()
        old = self.desk.summary()["strategies"]["momentum"]
        self.assertGreater(old["checked"]["count"], 0)
        with patch.dict(rules.STRATEGIES, momentum=replace(rules.STRATEGIES["momentum"], hold=15, version=2)):
            found = self.desk.summary()
            new = found["strategies"]["momentum"]
            self.assertEqual((new["signals"], new["forward"]["count"], new["checked"]["count"], new["gate"][0]["now"]), (0, 0, 0, 0))
            kept = next(e for e in found["earlier"] if e["strategy"] == "momentum")
            self.assertEqual((kept["version"], kept["checked"], kept["gate"]), (1, old["checked"], old["gate"]))
            self.assertEqual(found["finished"]["count"], sum(k["forward"]["count"] for k in found["strategies"].values()))
            self.assertIsNone(self.desk.run()["problem"])

    def test_a_silent_change_of_the_code_stops_the_scan(self) -> None:
        self.desk.run()
        with patch.object(rules, "code", lambda: "changed"):
            self.assertIn("cannot be changed", self.desk.run()["problem"])

    def test_an_older_record_goes_on(self) -> None:
        """Records from before the checks existed have no method or fingerprint yet."""
        ledger = Ledger(self.path)
        ledger.add("account", "start", {"capital": 100_000, "risk_percent": 0.5, "limits": LIMITS, "gate": {"signals": 100, "months": 12, "t": 3.0}}, self.clock)
        for rule in rules.STRATEGIES.values():
            ledger.add("rules", f"{rule.id}@1", rules.definition(rule), self.clock)
        self.assertIsNone(self.desk.run()["problem"])
        self.assertEqual(self.desk.ledger.read()["method"]["2"]["gate"], measure.GATE)


class ClaudeTests(DeskCase):
    def setUp(self) -> None:
        super().setUp()
        self.desk.run()
        self.signal = self.desk.waiting()[0]

    def answer(self, **change) -> str:
        point = {"text": "Won a large order", "source": "https://www.nseindia.com/x", "published": "2026-12-30"}
        return json.dumps({"assessments": [{"symbol": self.signal["symbol"], "stance": "supports", "summary": "A new order.", "points": [point], "unknown": "Margins", **change}]})

    def test_question_holds_no_prices_or_account_details(self) -> None:
        text = self.desk.question("signals")
        self.assertIn(self.signal["symbol"], text)
        for s in self.desk.waiting():
            for value in (s["close"], s["stop"], s["limit"], s["atr"], *(e[1] for e in s["evidence"])):
                self.assertNotIn(f"{value}", text)
        self.assertNotIn("₹", text)

    def test_unsourced_answers_are_refused(self) -> None:
        old = {"text": "x", "source": "http://a.com", "published": "2026-12-30"}
        for text in ("no json", self.answer(stance="buy"), self.answer(points=[]), self.answer(points=[old]), self.answer(points=[{**old, "source": "https://a.com", "published": "2027-05-01"}]), self.answer(symbol="ZZZ")):
            with self.assertRaises(claude.Unusable):
                self.desk.save_answer("signals", text)

    def test_assessment_is_locked_and_changes_no_decision(self) -> None:
        before = self.rows(id=self.signal["id"])[0]
        self.desk.save_answer("signals", "Here it is:\n```json\n" + self.answer() + "\n```")
        after = self.rows(id=self.signal["id"])[0]
        self.assertEqual(after["assessment"]["stance"], "supports")
        self.assertEqual({k: v for k, v in after.items() if k != "assessment"}, {k: v for k, v in before.items() if k != "assessment"})
        with self.assertRaises(claude.Unusable):  # a second view of the same signal
            self.desk.save_answer("signals", self.answer(stance="concerns"))

    def test_no_view_after_the_open(self) -> None:
        self.clock = at("2027-01-01T09:15")
        with self.assertRaises(claude.Unusable):
            self.desk.save_answer("signals", self.answer())

    def test_paid_calls_are_off(self) -> None:
        with self.assertRaises(Refused):
            self.desk.ask_claude("signals")


if __name__ == "__main__":
    unittest.main()

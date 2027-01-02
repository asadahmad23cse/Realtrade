"""The signals desk: no look-ahead, honest fills, a locked record and no way around the risk limits."""

import json
import math
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from src.desk import claude, rules, simulate
from src.desk.desk import MANUAL, Desk, Refused, next_session
from src.desk.ledger import Ledger
from src.desk.prices import Panel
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

    def table(self) -> pd.DataFrame:
        names = list(self.prices["close"].columns)
        return pd.DataFrame({"symbol": names, "turnover_rank": range(1, len(names) + 1), "series": "EQ", "suspect": False, "sessions": 320})

    def load(self, through, extra=frozenset(), again=False) -> Panel:
        self.asked += 1
        self.loaded = Panel({k: v.loc[:pd.Timestamp(through)] for k, v in self.prices.items()}, nse_to=through)
        return self.loaded


class DeskCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path, self.clock = Path(temp.name) / "signals.db", at("2026-12-31T18:30")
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
            self.desk.ledger.add("rules", f"breakout@{rules.VERSION}", {"hold": 99}, self.clock)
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

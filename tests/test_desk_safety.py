"""Missing prices, the total-loss stop, alerts and backups of the paper account. Invented prices and temporary records only."""

import math
import unittest
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from src.desk.desk import next_session
from src.desk.prices import Feed, Panel
from src.desk.review import review
from src.desk.watch import Watch, back_up
from src.experiment.journal import Journal
from src.risk.india_charges import IST
from tests.test_desk import LAST, LIMITS, DeskCase, at, invented

PRICES = ("open", "high", "low", "close")


class SafetyCase(DeskCase):
    def setUp(self) -> None:
        super().setUp()
        self.full, self.hidden = invented(), {}
        self.desk = self.build(self.full)
        original = self.desk.feed.load

        def load(through, extra=frozenset(), again=False):  # NSE's files end on 31 December. Later days come from Yahoo, with holes
            panel = original(through, extra, again)
            panel.nse_to = min(through, LAST)
            for (symbol, day) in self.hidden:
                for name in PRICES:
                    if pd.Timestamp(day) in panel.days:
                        panel.prices[name] = panel.prices[name].copy()
                        panel.prices[name].loc[pd.Timestamp(day), symbol] = math.nan
            return panel
        self.desk.feed.load = load
        self.desk.run()
        self.taken = self.rows(trade="accepted")

    def evening(self, day: date) -> None:
        self.clock = datetime.combine(day, datetime.min.time(), IST) + timedelta(hours=18, minutes=5)
        self.assertIsNone(self.desk.run()["problem"])

    def days(self, count: int) -> list[date]:
        out = [LAST]
        for _ in range(count):
            out.append(next_session(out[-1]))
        return out[1:]


class MissingPriceTests(SafetyCase):
    def test_a_purchase_waits_for_its_missing_price(self) -> None:
        row, days = self.taken[0], self.days(3)
        self.hidden = {(row["symbol"], days[0]): 1}
        self.evening(days[0])
        self.assertEqual(self.rows(id=row["id"])[0]["status"], "waiting")
        self.assertIn(row["symbol"], str(self.desk.alerts()))
        self.hidden = {}  # Yahoo fills the hole a day later
        self.evening(days[1])
        bought = self.desk.ledger.read()["entry"][row["id"]]
        self.assertEqual(bought["day"], days[0].isoformat())
        self.assertAlmostEqual(bought["price"], self.full["open"].at[pd.Timestamp(days[0]), row["symbol"]], places=3)

    def test_a_price_that_never_comes_ends_the_wait(self) -> None:
        row, days = self.taken[0], self.days(7)
        self.hidden = {(row["symbol"], days[0]): 1}
        for day in days:
            self.evening(day)
        self.assertEqual(self.rows(id=row["id"])[0]["status"], "expired")
        self.assertIn("No price came", self.desk.ledger.read()["entry"][row["id"]]["reason"])

    def test_a_day_without_trading_in_nse_files_is_final(self) -> None:
        row, days = self.taken[0], self.days(1)
        self.full["open"].loc[pd.Timestamp(days[0]), row["symbol"]] = math.nan
        original = self.desk.feed.load

        def official(*args, **options):
            panel = original(*args, **options)
            panel.nse_to = days[0]
            return panel
        self.desk.feed.load = official
        self.evening(days[0])
        self.assertEqual(self.desk.ledger.read()["entry"][row["id"]]["reason"], "No trading that day")

    def crash(self, symbol: str, days: list[date], stop: float) -> None:
        """Day 2 falls through the stop, day 3 is far lower."""
        for day, level in ((days[1], stop * 0.99), (days[2], stop * 0.80)):
            for name, factor in (("open", 1.001 if day == days[2] else 1.03), ("high", 1.04), ("low", 0.99), ("close", 1.0)):
                self.full[name].loc[pd.Timestamp(day), symbol] = level * factor

    def test_a_sale_waits_for_an_earlier_missing_day(self) -> None:
        row, days = self.taken[0], self.days(5)
        self.crash(row["symbol"], days, row["stop"])
        self.evening(days[0])
        self.assertEqual(self.rows(id=row["id"])[0]["status"], "open")
        self.hidden = {(row["symbol"], days[1]): 1}
        self.evening(days[1])
        self.assertIn(row["symbol"], str(self.desk.alerts()))
        self.evening(days[2])
        self.assertEqual(self.rows(id=row["id"])[0]["status"], "open")  # the stop may have been reached on the missing day
        self.hidden = {}
        self.evening(days[3])
        end = self.desk.ledger.read()["exit"][row["id"]]
        self.assertEqual((end["day"], end["reason"]), (days[1].isoformat(), "stop"))
        self.assertFalse(end["doubtful"])

    def test_a_sale_past_a_hole_is_doubtful(self) -> None:
        row, days = self.taken[0], self.days(8)
        self.crash(row["symbol"], days, row["stop"])
        self.hidden = {(row["symbol"], days[1]): 1}
        for day in days:
            self.evening(day)
        end = self.desk.ledger.read()["exit"][row["id"]]
        self.assertEqual((end["day"], end["doubtful"], end["missing"]), (days[2].isoformat(), True, 1))
        self.assertNotIn(row["id"], [r["id"] for r in self.desk.finished(self.desk.rows())])


class RestatedPriceTests(unittest.TestCase):
    """Yahoo sometimes restates old prices, for example after a rights issue."""

    def panel(self, factor, held: set) -> Panel:
        days = pd.bdate_range(end=LAST, periods=5).append(pd.DatetimeIndex(["2027-01-01"]))
        old = {n: pd.DataFrame({"A": 100.0, "B": 50.0}, days[:5]) for n in (*PRICES, "volume", "turnover", "dividend", "suspect", "unit", "restricted")}
        new = {n: pd.DataFrame({"A": 100.0, "B": 50.0}, days) for n in (*PRICES, "volume", "dividend")}
        for name in PRICES:
            new[name].loc[days[:5], "A"] *= factor
        new["estimated"] = pd.DataFrame(False, days, ["A", "B"])
        panel = Panel(old, nse_to=LAST)
        Feed(None, None)._extend(panel, new, held)
        return panel

    def test_a_held_share_keeps_its_price(self) -> None:
        last = pd.Timestamp("2027-01-01")
        self.assertTrue(np.isnan(self.panel(0.96, set()).prices["close"].at[last, "A"]))  # not held: left out as before
        held = self.panel(0.96, {"A"})
        self.assertEqual(held.prices["close"].at[last, "A"], 100.0)
        self.assertIn("A", held.differs)  # so it still gives no new signal
        self.assertEqual(held.prices["close"].at[last, "B"], 50.0)

    def test_erratic_prices_stay_out(self) -> None:
        erratic = self.panel(np.array([1.0, 0.9, 1.1, 1.0, 0.95]), {"A"})
        self.assertTrue(np.isnan(erratic.prices["close"].at[pd.Timestamp("2027-01-01"), "A"]))


class TotalLossTests(SafetyCase):
    LINE = [("2027-01-01", 100_000), ("2027-01-04", 110_000), ("2027-01-05", 98_500), ("2027-01-06", 109_000)]  # 10.5% below the peak, then a recovery

    def line(self, *more) -> list[dict]:
        return [{"day": d, "value": float(v), "held": 0.0} for d, v in (*self.LINE, *more)]

    def decide(self, line: list[dict]) -> dict:
        self.desk.curve = lambda origin, panel: line
        panel = self.desk.feed.loaded
        account = {**self.desk.account("auto", panel), "positions": []}
        close = float(panel.prices["close"]["S5"].iloc[-1])
        return self.desk._decide({"symbol": "S5", "day": LAST.isoformat(), "limit": close, "stop": close * 0.9}, account, panel)

    def test_it_stops_purchases_until_a_person_reviews(self) -> None:
        self.assertEqual(self.decide(self.line()[:2])["decision"], "accepted")
        stopped = self.decide(self.line())
        self.assertEqual((stopped["decision"], stopped["quantity"]), ("rejected", 0))
        self.assertIn("total-loss stop", stopped["reason"])
        self.assertIn("Total-loss stop", str(self.desk.alerts()))
        now = at("2027-01-06T20:00")
        with self.assertRaises(ValueError):
            review(self.desk.ledger, "auto", "ok", now)
        review(self.desk.ledger, "auto", "Checked every losing trade", now)
        self.assertEqual(self.decide(self.line())["decision"], "accepted")
        self.assertEqual(self.decide(self.line(("2027-01-07", 97_000)))["decision"], "rejected")  # counted again from the review
        self.assertGreater(self.desk.drop("manual", self.line()), 10)  # each account has its own review

    def test_a_changed_limit_is_recorded(self) -> None:
        before = len(self.desk.ledger.read()["account"])
        self.desk.start(self.clock)
        self.assertEqual(len(self.desk.ledger.read()["account"]), before)
        self.desk.config["risk"] = {**LIMITS, "max_total_drawdown_pct": 8.0}
        for _ in range(2):
            self.desk.start(self.clock)
        self.assertEqual(len(self.desk.ledger.read()["account"]), before + 1)
        self.assertEqual(self.desk.capital(), 100_000)


class WatchTests(DeskCase):
    def setUp(self) -> None:
        super().setUp()
        self.folder, self.told = self.path.parent / "copies", []
        self.desk = self.build(signals={"backup_folders": [str(self.folder)]})
        self.desk.run()
        self.watch = Watch(self.desk, lambda title, text: self.told.append(title))

    def test_a_copy_is_made_only_when_the_record_grew(self) -> None:
        first = back_up(self.path, self.folder)
        self.assertEqual(Journal(first).verify(), Journal(self.path).verify())
        self.assertIsNone(back_up(self.path, self.folder))
        self.desk.ledger.add("review", "auto:x", {"account": "auto", "day": "2026-12-31", "reason": "a longer record"}, self.clock)
        self.assertNotEqual(back_up(self.path, self.folder), first)
        self.assertEqual(len(list(self.folder.iterdir())), 2)

    def test_a_replaced_record_is_noticed_and_old_copies_stay(self) -> None:
        kept = back_up(self.path, self.folder)
        before = kept.read_bytes()
        self.path.unlink()
        self.clock = at("2026-12-31T19:30")
        self.desk = self.build(signals={"backup_folders": [str(self.folder)]})
        self.desk.run()
        Watch(self.desk, lambda title, text: self.told.append(title)).look()
        self.assertIn("wasn't backed up", str(self.told))
        self.assertEqual((kept.read_bytes(), len(list(self.folder.iterdir()))), (before, 1))

    def test_alerts_are_told_once_a_day_and_late_prices_only_when_it_lasts(self) -> None:
        self.watch.look()
        self.assertEqual(self.told, [])
        self.desk.state["problem"] = "Waiting for prices"
        for text, count in (("2026-12-31T18:30", 0), ("2026-12-31T20:00", 0), ("2026-12-31T20:31", 1), ("2026-12-31T22:00", 1), ("2027-01-01T20:32", 2)):
            self.clock = at(text)
            self.watch.look()
            self.assertEqual(len(self.told), count, text)

    def test_a_failing_notification_stops_nothing(self) -> None:
        def broken(title, text):
            raise OSError("no desktop")
        self.desk.config["signals"]["backup_folders"] = [str(self.path / "impossible")]  # a file, not a folder
        Watch(self.desk, broken).look()
        self.assertTrue(self.desk.state["backup_problem"])


if __name__ == "__main__":
    unittest.main()

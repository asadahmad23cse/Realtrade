"""The results experiment: locked history, honest timing, and the right verdict on known data."""

import gzip
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

from research import results_drift as app
from src.experiment import results_drift as drift
from src.experiment.journal import Journal, JournalError
from src.experiment.results_drift import DESIGN, Prices
from src.experiment.upstox_prices import TOKEN, PriceError, Upstox, parse_instruments
from src.risk.india_charges import IST

SEASON = "2026-12-31"


def ist(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=IST)


def flat_prices(sessions: pd.DatetimeIndex, names=("K1", "K2", "K3", "K4")) -> Prices:
    frame = pd.DataFrame(100.0, index=sessions, columns=list(names))
    return Prices(frame.copy(), frame.copy())


class TempCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.journal = Journal(self.folder / "j.db")


class JournalTests(TempCase):
    now = ist("2027-01-04T08:00")

    def test_rows_cannot_be_changed_or_deleted(self) -> None:
        self.assertTrue(self.journal.add("event", "A", {"x": 1}, self.now))
        self.assertFalse(self.journal.add("event", "A", {"x": 1}, self.now))
        with self.assertRaises(JournalError):
            self.journal.add("event", "A", {"x": 2}, self.now)
        db = sqlite3.connect(self.journal.path)
        self.addCleanup(db.close)
        for statement in ("UPDATE journal SET payload = '{}'", "DELETE FROM journal"):
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(statement)

    def test_tampering_around_the_guards_is_detected(self) -> None:
        for name in "ABC":
            self.journal.add("event", name, {"x": 1}, self.now)
        heads = self.folder / "heads.txt"
        app.save_head(self.journal, heads, self.now)
        db = sqlite3.connect(self.journal.path)
        db.execute("DROP TRIGGER no_delete")
        db.execute("DELETE FROM journal WHERE key = 'C'")
        db.commit()
        db.close()
        self.journal.verify()  # the chain alone can't see a missing last row...
        with self.assertRaises(JournalError):  # ...but the saved hash can
            app.check_history(self.journal, heads)
        db = sqlite3.connect(self.journal.path)
        db.execute("DROP TRIGGER no_update")
        db.execute("UPDATE journal SET payload = '{\"x\": 9}' WHERE key = 'A'")
        db.commit()
        db.close()
        with self.assertRaises(JournalError):
            self.journal.verify()

    def test_backdating_is_refused(self) -> None:
        self.journal.add("event", "A", {}, self.now)
        with self.assertRaises(JournalError):
            self.journal.add("event", "B", {}, self.now - timedelta(hours=1))


class TimingTests(unittest.TestCase):
    sessions = pd.bdate_range("2027-01-04", periods=60)  # starts on a Monday
    universe = {"companies": {"A": {"key": "K1", "covered": True}}}

    def decide(self, published: str, now: str, prices: Prices | None = None) -> dict | None:
        event = {"symbol": "A", "period": SEASON, "published_at": ist(published).isoformat()}
        return drift.decide("e", event, self.universe, prices or flat_prices(self.sessions), 0.04, ist(now))

    def test_first_full_session_after_publication(self) -> None:
        for published, session in (("2027-01-12T08:00", "2027-01-12"), ("2027-01-12T09:15", "2027-01-13"),
                                   ("2027-01-12T13:00", "2027-01-13"), ("2027-01-15T19:00", "2027-01-18")):
            self.assertEqual(self.decide(published, "2027-01-18T20:00")["session"], session)

    def test_no_decision_before_the_cutoff_and_none_counts_after_the_open(self) -> None:
        self.assertIsNone(self.decide("2027-01-12T20:00", "2027-01-13T18:29"))
        self.assertEqual(self.decide("2027-01-12T20:00", "2027-01-13T18:30")["status"], "ok")
        self.assertEqual(self.decide("2027-01-12T20:00", "2027-01-14T09:14")["status"], "ok")
        self.assertEqual(self.decide("2027-01-12T20:00", "2027-01-14T09:15")["status"], "late")

    def test_decision_ignores_later_prices(self) -> None:
        prices = flat_prices(self.sessions)
        prices.close.loc["2027-01-13", "K1"] = 110.0
        before = self.decide("2027-01-12T20:00", "2027-01-14T08:00", prices)
        self.assertAlmostEqual(before["reaction"], 0.10 - 0.025)
        prices.close.loc["2027-01-14":] *= 3
        prices.open.loc["2027-01-14":] *= 3
        self.assertEqual(self.decide("2027-01-12T20:00", "2027-01-14T08:00", prices), before)

    def test_trade_runs_from_next_open_for_twenty_sessions(self) -> None:
        prices = flat_prices(self.sessions)
        start = self.sessions.get_loc("2027-01-13") + 1
        prices.open.iloc[start, 0], prices.open.iloc[start + 20, 0] = 100.0, 112.0
        decision = {"session": "2027-01-13"}
        self.assertAlmostEqual(drift.settle(decision, "K1", prices)["normal"]["gross"], 0.12)
        early = Prices(prices.open.iloc[:start + 21], prices.close.iloc[:start + 21])
        self.assertIsNone(drift.settle(decision, "K1", early))  # the delayed trade is still open

    def test_vanished_company_is_a_loss_not_a_gap(self) -> None:
        prices = flat_prices(self.sessions)
        gone = self.sessions.get_loc("2027-01-13") + 5
        prices.open.iloc[gone:, 0] = prices.close.iloc[gone:, 0] = np.nan
        self.assertEqual(drift.settle({"session": "2027-01-13"}, "K1", prices)["normal"]["gross"], -0.3)

    def test_split_waits_for_review(self) -> None:
        prices = flat_prices(self.sessions)
        prices.open.loc["2027-01-25":, "K1"] = prices.close.loc["2027-01-25":, "K1"] = 50.0
        self.assertEqual(drift.settle({"session": "2027-01-13"}, "K1", prices)["normal"]["status"], "review")

    def test_round_trip_cost(self) -> None:
        # 0.15% twice + 0.1187% + 0.1037% + Rs 15.34 on Rs 50,000
        self.assertAlmostEqual(drift.round_trip_cost(0.0015, date(2027, 1, 14)), 0.005532, places=5)


class UncertaintyTests(unittest.TestCase):
    def test_range_covers_disagreement_between_seasons(self) -> None:
        # Two good and two bad seasons with almost no noise inside each: weeks alone would look certain.
        rows = [{"season": str(s), "week": f"{s}-{i % 5}", "C": i < 20, "gross": (effect if i < 20 else 0) + i * 1e-5}
                for s, effect in enumerate((0.08, 0.07, -0.01, -0.02)) for i in range(100)]
        frame = pd.DataFrame(rows)
        frame["net"] = frame["gross"]
        result = drift.advantage(frame, frame["C"])
        self.assertAlmostEqual(result["advantage"], 0.0295, places=3)
        self.assertLess(result["low"], 0)
        self.assertGreater(result["high"], 0.1)


class InputTests(TempCase):
    now = ist("2027-01-12T21:00")

    def setUp(self) -> None:
        super().setUp()
        app.register(self.journal, ist("2027-01-04T08:00"), "abc")
        self.journal.add("universe", SEASON, {"companies": {"A": {"key": "K1", "covered": True}}}, ist("2027-01-05T08:00"))
        self.row = {"symbol": "a", "period": SEASON, "published_at": "2027-01-12T18:05:00+05:30", "source": "exchange", "link": ""}

    def test_bad_events_are_refused_with_a_reason(self) -> None:
        for change, words in (
            ({"published_at": "2027-01-12T18:05:00"}, "time zone"), ({"published_at": "2027-01-12T00:00:00+05:30"}, "only a date"),
            ({"published_at": "2027-01-13T18:05:00+05:30"}, "future"), ({"published_at": "2027-01-04T18:05:00+05:30"}, "before the universe"),
            ({"symbol": "ZZ"}, "not one of"), ({"period": "2026-11-30"}, "quarter end"), ({"source": " "}, "no source"),
        ):
            refused = app.add_events(self.journal, [{**self.row, **change}], self.now)
            self.assertIn(words, list(refused.values())[0])
        self.assertEqual(self.journal.read("event"), {})

    def test_first_publication_stands(self) -> None:
        self.assertEqual(app.add_events(self.journal, [self.row, self.row], self.now), {})
        refused = app.add_events(self.journal, [{**self.row, "published_at": "2027-01-12T19:00:00+05:30"}], self.now)
        self.assertIn("first record stands", list(refused.values())[0])
        self.assertEqual(list(self.journal.read("event")), [f"{SEASON}|A"])

    def test_scores_need_dated_evidence_and_are_final(self) -> None:
        app.add_events(self.journal, [self.row], self.now)
        good = {"event_id": f"{SEASON}|A", "score": 4, "contradicting": [], "missing": [], "invalidation": "margin falls",
                "model": "m", "prompt_version": "1",
                "evidence": [{"text": "Profit rose", "source": "filing p.2", "published_at": "2027-01-12T18:05:00+05:30"}]}
        future = [{**good["evidence"][0], "published_at": "2027-02-01T10:00:00+05:30"}]
        for bad in ({"score": 6}, {"score": "4"}, {"evidence": []}, {"evidence": future}, {"invalidation": ""}, {"event_id": "x"}):
            self.assertEqual(len(app.add_scores(self.journal, [{**good, **bad}], self.now)), 1, bad)
        self.assertEqual(app.add_scores(self.journal, [good], self.now), {})
        self.assertIn("first score stands", list(app.add_scores(self.journal, [{**good, "score": 1}], self.now).values())[0])

    def test_changed_rules_stop_everything(self) -> None:
        with patch.dict(DESIGN, {"first_season_threshold": 0.02}), self.assertRaises(JournalError):
            app.add_events(self.journal, [self.row], self.now)

    def test_slow_download_past_the_open_is_late(self) -> None:
        app.add_events(self.journal, [self.row], self.now)
        prices = flat_prices(pd.bdate_range("2027-01-04", "2027-01-13"))
        times = iter([ist("2027-01-14T09:16")] * 3)
        self.assertEqual(app.daily(self.journal, lambda keys: prices, lambda: next(times))["late"], 1)

    def test_split_correction_changes_only_the_split(self) -> None:
        leg = {"status": "review", "entry": 100.0, "exit": 55.0, "gross": -0.45, "entry_session": "2027-01-14", "exit_session": "2027-02-11"}
        self.journal.add("outcome", "e", {"normal": leg, "delayed": {**leg, "entry_session": "2027-01-15", "entry": 50.0}}, self.now)
        app.resolve(self.journal, "e", 2.0, "2027-01-15", "exchange notice", self.now)
        fixed = app.resolved_outcomes(self.journal)["e"]
        self.assertAlmostEqual(fixed["normal"]["gross"], 0.10)
        self.assertAlmostEqual(fixed["delayed"]["gross"], 0.10)  # bought after the split


class UpstoxTests(unittest.TestCase):
    def setUp(self) -> None:
        env = patch.dict(os.environ, {TOKEN: "test-token"})
        env.start()
        self.addCleanup(env.stop)

    def test_documented_answer_is_read_and_the_right_address_used(self) -> None:
        session = MagicMock()
        session.get.return_value.status_code = 200
        session.get.return_value.json.return_value = {"status": "success", "data": {"candles": [
            ["2025-01-02T00:00:00+05:30", 53.1, 53.95, 51.6, 52.05, 235519861, 0],
            ["2025-01-01T00:00:00+05:30", 50.35, 56.85, 49.35, 52.8, 1004998611, 0]]}}
        bars = Upstox(session, lambda s: None).candles("NSE_EQ|INE848E01016", date(2025, 1, 1), date(2025, 1, 2))
        self.assertEqual(session.get.call_args.args[0],
                         "https://api.upstox.com/v3/historical-candle/NSE_EQ%7CINE848E01016/days/1/2025-01-02/2025-01-01")
        self.assertEqual(bars["open"].tolist(), [50.35, 53.1])

    def test_failures_stop_instead_of_filling_gaps(self) -> None:
        session = MagicMock()
        session.get.return_value.status_code = 500
        with self.assertRaises(PriceError):
            Upstox(session, lambda s: None).history(["A", "B", "C"], date(2025, 1, 1), date(2025, 1, 2))
        session.get.return_value.status_code = 401
        with self.assertRaises(PermissionError):
            Upstox(session, lambda s: None).history(["A"], date(2025, 1, 1), date(2025, 1, 2))
        os.environ[TOKEN] = ""
        self.assertRaises(PriceError, Upstox)

    def test_funds_are_not_companies(self) -> None:
        row = {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "A", "instrument_key": "K", "isin": "INE1"}
        raw = gzip.compress(json.dumps([row, {**row, "trading_symbol": "ETF", "isin": "INF1"}]).encode())
        self.assertEqual(parse_instruments(raw), {"A": "K"})


class FullSeasonTests(TempCase):
    """Runs four seasons day by day through the real commands."""

    def setUp(self) -> None:
        super().setUp()

        def connect(journal: Journal) -> sqlite3.Connection:
            db = sqlite3.connect(journal.path, isolation_level=None)
            db.execute("PRAGMA synchronous = OFF")  # thousands of test writes needn't survive a power cut
            return db

        fast = patch.object(Journal, "_connect", connect)
        fast.start()
        self.addCleanup(fast.stop)

    def run_seasons(self, drift_per_session: float) -> dict:
        small = patch.dict(DESIGN, {"universe_size": 60, "covered_companies": 10, "resamples": 1000})
        small.start()
        self.addCleanup(small.stop)
        rng = np.random.default_rng(3)
        sessions = pd.bdate_range("2025-10-01", "2028-02-01")
        names = [f"S{i}" for i in range(60)]
        moves = rng.normal(0, 0.012, (len(sessions), 60)) + rng.normal(0, 0.008, (len(sessions), 1))
        periods = ["2026-12-31", "2027-03-31", "2027-06-30", "2027-09-30"]
        evenings: dict[date, list[dict]] = {}
        for period in periods:
            days = [d for d in sessions if 12 <= (d.date() - date.fromisoformat(period)).days <= 45]
            for column, name in enumerate(names):
                day = days[rng.integers(len(days))]
                at = sessions.get_loc(day) + 1
                shock = rng.normal(0, 0.06)
                moves[at, column] += shock
                if shock > 0.04:
                    moves[at + 1:at + 21, column] += drift_per_session
                evenings.setdefault(day.date(), []).append({
                    "symbol": name, "period": period, "source": "test",
                    "published_at": datetime.combine(day.date(), time(20), IST).isoformat()})
        close = pd.DataFrame(100 * np.exp(np.cumsum(moves, axis=0)), index=sessions, columns=names)
        prices = (close.shift(1).fillna(100.0), close)  # opens at the previous close

        app.register(self.journal, ist("2027-01-04T07:00"), "abc")
        for day in pd.bdate_range("2027-01-04", "2028-01-31"):
            morning = datetime.combine(day.date(), time(8), IST)
            known = [frame.loc[:day - timedelta(days=1)] for frame in prices]
            for period in periods:
                if 1 <= (day.date() - date.fromisoformat(period)).days <= 8 and period not in self.journal.read("universe"):
                    history = {n: pd.DataFrame({"open": known[0][n], "close": known[1][n], "volume": 1e5}) for n in names}
                    app.add_universe(self.journal, period, {n: n for n in names}, history, morning)
            app.daily(self.journal, lambda keys: Prices(*known), lambda: morning)
            if day.date() in evenings:
                refused = app.add_events(self.journal, evenings[day.date()], datetime.combine(day.date(), time(21), IST))
                self.assertEqual(refused, {})
        self.journal.verify()
        return app.report(self.journal, ist("2028-01-31T09:00"))

    def test_planted_drift_passes(self) -> None:
        out = self.run_seasons(0.004)
        self.assertEqual(out["complete"], 4)
        self.assertEqual(sum(s["events"] for s in out["seasons"].values()), 240)
        self.assertEqual(out["result"]["decision"], "pass to extended paper trading")
        self.assertGreater(out["result"]["primary"]["advantage"], 0.03)

    def test_reversal_fails_and_early_results_stay_hidden(self) -> None:
        out = self.run_seasons(-0.002)
        self.assertEqual(out["result"]["decision"], "fail: abandon")
        early = app.report(self.journal, ist("2027-05-01T09:00"))
        self.assertIsNone(early["result"])
        self.assertNotIn("advantage", json.dumps(early))


if __name__ == "__main__":
    unittest.main()

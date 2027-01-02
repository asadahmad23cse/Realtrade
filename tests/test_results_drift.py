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
from src.experiment import corporate_actions, fingerprint, results_drift as drift
from src.experiment.corporate_actions import Action, parse_upstox
from src.experiment.journal import Journal, JournalError
from src.experiment.nse_calendar import CALENDAR, CalendarError, NseCalendar
from src.experiment.results_drift import DESIGN, Prices
from src.experiment.upstox_prices import TOKEN, PriceError, Upstox, parse_instruments, parse_minutes
from src.risk.india_charges import IST

SEASON = "2026-12-31"
BARS = {"reaction": 0.04, "reaction_same_day": 0.04, "reaction_after_minute": 0.04}


def ist(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=IST)


def flat_prices(sessions: pd.DatetimeIndex, names=("K1", "K2", "K3", "K4")) -> Prices:
    frame = pd.DataFrame(100.0, index=sessions, columns=list(names))
    return Prices(frame.copy(), frame.copy())


class FakeSource:
    def __init__(self, prices: Prices, actions=None, minutes=None):
        self._prices, self._actions, self._minutes = prices, actions or {}, minutes or {}

    def prices(self, keys):
        return self._prices

    def actions(self, key):
        found = self._actions.get(key, [])
        if isinstance(found, Exception):
            raise found
        return found

    def minutes(self, key, day):
        if (key, day) not in self._minutes:
            raise PriceError("none")
        return self._minutes[key, day]


def minute_bars(day: str, changes: dict[str, float], start: float = 100.0) -> pd.DataFrame:
    """One-minute bars that stay flat, apart from a hundred-millionth of movement, except at the given bar starts."""
    times = pd.date_range(f"{day} 09:15", f"{day} 15:29", freq="1min", tz=IST)
    close = pd.Series(np.nan, index=times)
    close.iloc[0] = start
    for clock, price in changes.items():
        close[pd.Timestamp(f"{day} {clock}", tz=IST)] = price
    close = close.ffill() * (1 + 1e-8 * (np.arange(len(times)) % 2))
    return pd.DataFrame({"open": close.shift(1).fillna(start), "close": close, "volume": 100.0})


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
        return drift.decide(event, self.universe, prices or flat_prices(self.sessions), BARS, ist(now))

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
        start = prices.open.index.get_loc("2027-01-13") + 1
        prices.open.iloc[start, 0], prices.open.iloc[start + 20, 0] = 100.0, 112.0
        decision = {"session": "2027-01-13"}
        self.assertAlmostEqual(drift.settle(decision, "K1", prices)["normal"]["gross"], 0.12)
        early = Prices(prices.open.iloc[:start + 21], prices.close.iloc[:start + 21])
        self.assertIsNone(drift.settle(decision, "K1", early))  # the delayed trade is still open

    def test_vanished_company_is_a_loss_not_a_gap(self) -> None:
        prices = flat_prices(self.sessions)
        gone = prices.open.index.get_loc("2027-01-13") + 5
        prices.open.iloc[gone:, 0] = prices.close.iloc[gone:, 0] = np.nan
        self.assertEqual(drift.settle({"session": "2027-01-13"}, "K1", prices)["normal"]["gross"], -0.3)

    def test_split_waits_for_review(self) -> None:
        prices = flat_prices(self.sessions)
        prices.open.loc["2027-01-25":, "K1"] = prices.close.loc["2027-01-25":, "K1"] = 50.0
        self.assertEqual(drift.settle({"session": "2027-01-13"}, "K1", prices)["normal"]["status"], "review")

    def test_round_trip_cost(self) -> None:
        # 0.15% twice + 0.1187% + 0.1037% + Rs 15.34 on Rs 50,000
        self.assertAlmostEqual(drift.round_trip_cost(0.0015, date(2027, 1, 14)), 0.005532, places=5)


def season_frame(seasons: int, strong: int = 50, others: int = 150, weeks: int = 5, effect=lambda s: 0.03, noise: float = 0.05) -> pd.DataFrame:
    rng = np.random.default_rng(1)
    rows = []
    for season in range(seasons):
        for i in range(strong + others):
            gross = (effect(season) if i < strong else 0.0) + rng.normal(0, noise)
            rows.append({"season": str(season), "week": f"{season}-{i % weeks}", "C": i < strong, "gross": gross, "price_only": gross,
                         "delayed_gross": gross, "net": gross - 0.0055, "stressed_net": gross - 0.0085})
    return pd.DataFrame(rows)


class EvidenceTests(unittest.TestCase):
    def test_reviewers_example_is_not_a_pass(self) -> None:
        """Four seasons submitted, but strong events (+7%) only in the first: 15 events in all."""
        rows = []
        for season in range(4):
            for week in range(5):
                for i in range(6):
                    strong = season == 0 and i < 3
                    gross = 0.07 if strong else 0.0
                    rows.append({"season": str(season), "week": f"{season}-{week}", "C": strong, "gross": gross, "price_only": gross,
                                 "delayed_gross": gross, "net": gross - 0.005, "stressed_net": gross - 0.009})
        result = drift.verdict(pd.DataFrame(rows), 4)
        self.assertEqual(result["decision"], "insufficient evidence")
        self.assertIsNone(result["primary"])
        self.assertEqual(sorted(result["problems"]), ["0", "1", "2", "3"])

    def test_one_thin_season_blocks_any_verdict(self) -> None:
        full = season_frame(4)
        self.assertEqual(drift.verdict(full, 4)["decision"], "pass to extended paper trading")
        last = full["season"] == "3"
        cases = {
            "39 strong": full.drop(index=full[last & full["C"]].index[:11]),
            "99 others": full.drop(index=full[last & ~full["C"]].index[:51]),
            "3 weeks": full.assign(week=full["week"].where(~last | ~full["C"], "3-" + (full.index % 3).astype(str))),
            "missing season": full[~last],
        }
        for name, frame in cases.items():
            for seasons in (2, 4, 8):
                self.assertEqual(drift.verdict(frame, seasons)["decision"], "insufficient evidence", name)

    def test_exact_minimum_is_accepted(self) -> None:
        self.assertNotEqual(drift.verdict(season_frame(4, strong=40, others=100, weeks=4), 4)["decision"], "insufficient evidence")

    def test_empty_evidence(self) -> None:
        self.assertEqual(drift.verdict(pd.DataFrame(), 4)["decision"], "insufficient evidence")

    def test_range_covers_disagreement_between_seasons(self) -> None:
        # Two good and two bad seasons with almost no noise inside each: weeks alone would look certain.
        frame = season_frame(4, effect=lambda s: (0.08, 0.07, -0.01, -0.02)[s], noise=1e-4)
        result = drift.advantage(frame, frame["C"], net="gross")
        self.assertAlmostEqual(result["advantage"], 0.03, places=3)
        self.assertLess(result["low"], 0)
        self.assertGreater(result["high"], 0.1)

    def test_cost_choices_differ_by_exactly_the_costs(self) -> None:
        frame = season_frame(4)
        main, other = drift.advantage(frame, frame["C"]), drift.sensitivities(frame)
        self.assertAlmostEqual(other["same_costs_for_both_groups"]["advantage"], main["advantage"] + 0.0055)
        self.assertAlmostEqual(other["no_costs_for_either_group"]["advantage"], main["advantage"] + 0.0055)


class StoppingTests(TempCase):
    """Seasons written straight into the journal, so that each one's result is known."""
    periods = ["2026-12-31", "2027-03-31", "2027-06-30", "2027-09-30"]
    later = ist("2027-12-20T09:00")

    def setUp(self) -> None:
        super().setUp()
        small = patch.dict(DESIGN, {"resamples": 500, "minimum_strong": 5, "minimum_others": 10, "minimum_strong_weeks": 2})
        small.start()
        self.addCleanup(small.stop)
        app.register(self.journal, ist("2027-01-04T08:00"), "abc")

    def add_season(self, period: str, effect: float, count: int = 20) -> None:
        start = date.fromisoformat(period) + timedelta(days=15)
        at = datetime.combine(start, time(8), IST)
        names = [f"{period}-{i}" for i in range(count)]
        self.journal.add("universe", period, {"companies": {n: {"key": n, "covered": False} for n in names}}, at)
        for i, name in enumerate(names):
            key, strong = drift.event_id(period, name), i % 3 == 0
            day = start + timedelta(days=7 * (i % 4))
            gross = (effect if strong else 0.0) + 0.001 * (i % 2)
            leg = {"status": "ok", "gross": gross, "price_only": gross, "entry_session": (day + timedelta(days=1)).isoformat()}
            self.journal.add("event", key, {"symbol": name, "period": period, "published_at": at.isoformat()}, at)
            self.journal.add("decision", key, {
                "season": period, "symbol": name, "session": day.isoformat(), "status": "ok", "strong": strong, "covered": False,
                "momentum_ok": True, "reaction": 0.0, "deadline": datetime.combine(day + timedelta(days=1), time(9, 15), IST).isoformat()}, at)
            self.journal.add("outcome", key, {"normal": leg, "delayed": leg}, at)

    def decisions(self, now: datetime) -> dict:
        return {k: v["decision"] for k, v in app.report(self.journal, now)["decisions"].items()}

    def test_reviewers_stop_is_not_reversed_even_if_nobody_looked(self) -> None:
        for period, effect in zip(self.periods, (-0.03, -0.03, 0.05, 0.05)):
            self.add_season(period, effect)
        out = app.report(self.journal, self.later)  # the first report ever run comes after all four seasons
        self.assertEqual({k: v["decision"] for k, v in out["decisions"].items()}, {"2": "stop: no effect"})
        self.assertEqual((out["ended"], out["counted"]), (True, 4))
        self.assertEqual(out["result"], {"checkpoint": "2", "decision": "stop: no effect", "seasons_used": self.periods[:2]})
        with self.assertRaisesRegex(ValueError, "ended"):
            app.add_universe(self.journal, "2027-12-31", {}, {}, ist("2028-01-03T09:00"))

    def test_final_verdict_outlives_later_seasons_and_changed_code(self) -> None:
        for period, effect in zip(self.periods[:2], (-0.03, -0.03)):
            self.add_season(period, effect)
        self.assertEqual(self.decisions(ist("2027-06-20T09:00")), {"2": "stop: no effect"})
        rows = self.journal.verify()
        for period in self.periods[2:]:
            self.add_season(period, 0.10)
        with patch.object(drift, "verdict", return_value={"decision": "pass to extended paper trading"}) as again:
            self.assertEqual(self.decisions(self.later), {"2": "stop: no effect"})
            again.assert_not_called()
        self.assertTrue(self.journal.contains_hash(rows[1]))

    def test_recorded_continue_stands_when_corrected_code_disagrees(self) -> None:
        for period in self.periods[:2]:
            self.add_season(period, 0.05)
        self.assertEqual(self.decisions(ist("2027-06-20T09:00")), {"2": "continue"})
        for period in self.periods[2:]:
            self.add_season(period, 0.05)
        answers = {2: "stop: no effect", 4: "fail: abandon"}
        with patch.object(drift, "verdict", side_effect=lambda frame, n: {"decision": answers[n]}):
            self.assertEqual(self.decisions(self.later), {"2": "continue", "4": "fail: abandon"})

    def test_pass_is_final_too_and_is_recorded_once(self) -> None:
        for period in self.periods:
            self.add_season(period, 0.05)
        first = app.report(self.journal, self.later)
        self.assertEqual([v["decision"] for v in first["decisions"].values()], ["continue", "pass to extended paper trading"])
        self.assertIn("arms", first["result"])
        stored = self.journal.read("verdict")
        self.assertNotIn("primary", stored["2"])  # early figures stay hidden, in the journal as well
        self.assertAlmostEqual(stored["4"]["primary"]["advantage"], first["result"]["primary"]["advantage"])
        count = self.journal.verify()[0]
        self.assertEqual(app.report(self.journal, self.later + timedelta(days=9))["decisions"], first["decisions"])
        self.assertEqual(self.journal.verify()[0], count)

    def test_closed_season_and_season_order_are_fixed(self) -> None:
        self.add_season(self.periods[1], 0.0)
        app.report(self.journal, self.later)
        row = {"symbol": f"{self.periods[1]}-0", "period": self.periods[1], "published_at": "2027-12-19T18:00:00+05:30", "source": "x"}
        self.assertEqual(list(app.add_events(self.journal, [row], self.later).values()), ["this season is closed"])
        with self.assertRaisesRegex(ValueError, "in order"):
            app.add_universe(self.journal, self.periods[0], {}, {}, self.later)

    def test_nothing_is_shown_before_the_first_decision_point(self) -> None:
        self.add_season(self.periods[0], 0.05)
        out = app.report(self.journal, ist("2027-04-10T09:00"))
        self.assertEqual((out["counted"], out["result"], out["decisions"]), (1, None, {}))
        self.assertNotIn("advantage", json.dumps(out))

    def test_daily_records_the_decision_without_a_report(self) -> None:
        for period in self.periods[:2]:
            self.add_season(period, -0.03)
        app.daily(self.journal, FakeSource(flat_prices(pd.bdate_range("2027-01-04", periods=20))), lambda: ist("2027-06-20T09:00"))
        self.assertEqual(self.journal.read("verdict")["2"]["decision"], "stop: no effect")

    def test_every_order_of_decisions(self) -> None:
        keep, unsure = "continue", "inconclusive: continue unchanged"
        names = [str(n) for n in range(10)]
        frame = pd.DataFrame({"season": names})
        cases = [
            (["stop: no effect"], 8, ["2"]), ([keep, "fail: abandon"], 8, ["2", "4"]), ([keep, "pass to extended paper trading"], 8, ["2", "4"]),
            ([keep, unsure, "inconclusive: stop"], 8, ["2", "4", "8"]), ([keep, unsure], 7, ["2", "4"]), ([], 1, []),
        ]
        for answers, seasons, expected in cases:
            with patch.object(drift, "verdict", side_effect=[{"decision": a} for a in answers]):
                points = drift.checkpoints(frame, [(n, True) for n in names[:seasons]])
            self.assertEqual([p["checkpoint"] for p in points], expected)
        with patch.object(drift, "verdict", side_effect=[{"decision": keep}, {"decision": unsure}]):
            points = drift.checkpoints(frame, [(n, int(n) < 7) for n in names] + [("10", True)])
        self.assertEqual([p["checkpoint"] for p in points], ["2", "4", "maximum"])  # an 11th season can't rescue it
        self.assertTrue(drift.is_final(points[-1]["decision"]))

    def test_simulation_and_report_reach_the_same_decisions(self) -> None:
        import research.results_drift_power as power
        rng = np.random.default_rng(5)
        small = patch.object(power, "REPORTERS", 120)
        small.start()
        self.addCleanup(small.stop)
        seen = set()
        for trial, net in enumerate((-0.05, -0.02, 0.0, 0.04, 0.10)):
            journal = Journal(self.folder / f"{trial}.db")
            app.register(journal, ist("2027-01-04T08:00"), "abc")
            seasons = [power.season(rng, s, {**power.DEFAULT, "net": net}).assign(season=p) for s, p in enumerate(self.periods)]
            frame = pd.concat(seasons, ignore_index=True)
            for arm in ("C2", "D", "E", "F", "R", "S", "S_after"):
                frame[arm] = frame["C"]
            frame = frame.assign(S_known=True, S_after_known=True, score=np.nan)
            for p in self.periods:
                journal.add("universe", p, {"companies": {"A": {"key": "K"}}}, ist("2027-01-05T08:00"))
                journal.add("event", p, {"period": p}, ist("2027-01-05T08:00"))
                journal.add("decision", p, {"season": p, "status": "late"}, ist("2027-01-05T08:00"))
            with patch.object(drift, "assemble", return_value=frame):
                real = {k: v["decision"] for k, v in app.report(journal, self.later)["decisions"].items()}
            simulated = {p["checkpoint"]: p["decision"] for p in drift.checkpoints(frame, [(p, True) for p in self.periods])}
            self.assertEqual(real, simulated)
            seen.add(tuple(real.values()))
        self.assertGreater(len(seen), 1)


class OverlapTests(TempCase):
    """Late results of one quarter are still open when the next quarter's results arrive."""
    first, second = "2026-12-31", "2027-03-31"

    def test_changed_companies_settle_in_their_own_season(self) -> None:
        app.register(self.journal, ist("2027-01-04T08:00"), "abc")
        sessions = pd.bdate_range("2027-03-01", "2027-06-10")
        prices = flat_prices(sessions, names=("K1", "K2", "K3"))
        members = {self.first: {"A": "K1", "BOTH": "K3"}, self.second: {"B": "K2", "BOTH": "K3"}}
        for period, names in members.items():
            self.journal.add("universe", period, {"companies": {n: {"key": k, "covered": True} for n, k in names.items()}}, ist("2027-04-02T08:00"))
        days = {(self.first, "A"): "2027-04-20", (self.first, "BOTH"): "2027-04-20", (self.second, "B"): "2027-04-21", (self.second, "BOTH"): "2027-04-22"}
        rows = [{"symbol": s, "period": p, "published_at": f"{d}T18:00:00+05:30", "source": "x"} for (p, s), d in days.items()]
        asked = []

        class Strict(FakeSource):
            def prices(self, keys):
                asked.append(tuple(sorted(keys)))
                known = lambda f: f.loc[:pd.Timestamp(now.date()) - timedelta(days=1), keys]
                return Prices(known(prices.open), known(prices.close))

        for day in prices.close.index[prices.close.index >= "2027-04-20"]:
            now = datetime.combine(day.date(), time(8), IST)
            if any(app.waiting(self.journal)):
                app.daily(self.journal, Strict(prices), lambda: now)
            tonight = [row for row in rows if row["published_at"].startswith(day.date().isoformat())]
            self.assertEqual(app.add_events(self.journal, tonight, datetime.combine(day.date(), time(19), IST)), {})
        self.assertEqual({d["status"] for d in self.journal.read("decision").values()}, {"ok"})
        self.assertEqual(set(self.journal.read("outcome")), {drift.event_id(p, s) for p, s in days})
        self.assertEqual(set(asked), {("K1", "K3"), ("K2", "K3")})

    def test_open_trade_of_the_old_season_does_not_block_the_new_one(self) -> None:
        app.register(self.journal, ist("2027-01-04T08:00"), "abc")
        for period, name, key in ((self.first, "A", "K1"), (self.second, "B", "K2")):
            self.journal.add("universe", period, {"companies": {name: {"key": key, "covered": True}}}, ist("2027-04-02T08:00"))
        for period, name, session in ((self.first, "A", "2027-04-21"), (self.second, "B", "2027-04-20")):
            self.journal.add("decision", f"{period}|{name}", {
                "season": period, "symbol": name, "session": session, "status": "ok", "strong": False, "reaction": 0.0,
                "deadline": ist("2027-04-22T09:15").isoformat()}, ist("2027-04-21T20:00"))
        prices = flat_prices(pd.bdate_range("2027-04-01", "2027-06-30"))
        last = prices.close.index[prices.close.index.get_loc("2027-04-20") + 1 + DESIGN["holding_sessions"] + DESIGN["delay_sessions"]]
        known = Prices(prices.open.loc[:last], prices.close.loc[:last])
        counts = app.daily(self.journal, FakeSource(known), lambda: datetime.combine(last.date() + timedelta(days=1), time(8), IST))
        self.assertEqual(counts["settled"], 1)
        self.assertEqual(list(self.journal.read("outcome")), [f"{self.second}|B"])
        self.assertEqual(list(app.waiting(self.journal)[1]), [f"{self.first}|A"])

    def test_random_group_is_drawn_within_each_season(self) -> None:
        leg = {"status": "ok", "gross": 0.0, "price_only": 0.0, "entry_session": "2027-04-21"}
        decisions = {f"{p}|{i}": {"season": p, "session": "2027-04-20", "status": "ok", "strong": p == self.first and i < 5, "covered": False,
                                  "momentum_ok": True, "reaction": 0.0, "deadline": ist("2027-04-21T09:15").isoformat(), "_at": ist("2027-04-20T20:00")}
                     for p in (self.first, self.second) for i in range(20)}
        frame = drift.assemble(decisions, {k: {"normal": leg, "delayed": leg} for k in decisions}, {}, {}, "seed")
        self.assertEqual(frame[frame["R"]].groupby("season").size().to_dict(), {self.first: 5})


class CalendarTests(unittest.TestCase):
    def test_2027_matches_the_circular(self) -> None:
        weekdays = [d.date() for d in pd.bdate_range("2027-01-01", "2027-12-31")]
        closed = [d for d in weekdays if not CALENDAR.is_session(d)]
        self.assertEqual([d.strftime("%d %b") for d in closed], [
            "26 Jan", "10 Mar", "22 Mar", "26 Mar", "14 Apr", "15 Apr", "19 Apr", "17 May", "16 Jun", "29 Oct"])
        self.assertFalse(CALENDAR.is_session(date(2027, 2, 6)))

    def test_deadline_skips_holidays_and_weekends(self) -> None:
        self.assertEqual(CALENDAR.session_after(date(2027, 1, 25)), date(2027, 1, 27))
        self.assertEqual(CALENDAR.session_after(date(2027, 3, 25)), date(2027, 3, 29))
        self.assertEqual(CALENDAR.session_after(date(2027, 4, 13)), date(2027, 4, 16))
        event = {"symbol": "A", "period": SEASON, "published_at": ist("2027-01-22T20:00").isoformat()}
        universe = {"companies": {"A": {"key": "K1", "covered": True}}}
        prices = flat_prices(pd.bdate_range("2027-01-04", periods=60))
        # Reaction on Monday 25 January; Tuesday is a holiday, so the trade opens on Wednesday.
        for now, status in (("2027-01-26T12:00", "ok"), ("2027-01-27T09:14", "ok"), ("2027-01-27T09:15", "late")):
            self.assertEqual(drift.decide(event, universe, prices, BARS, ist(now))["status"], status)
        self.assertEqual(drift.reaction_day(ist("2027-01-25T20:00")), date(2027, 1, 27))

    def test_unknown_year_and_weekend_session(self) -> None:
        with self.assertRaises(CalendarError):
            CALENDAR.session_after(date(2027, 12, 31))
        special = NseCalendar({"2027": {"closed": [], "weekend_sessions": ["2027-02-06"]}})
        self.assertEqual(special.session_after(date(2027, 2, 5)), date(2027, 2, 6))

    def test_missing_or_unexpected_price_day_is_an_error(self) -> None:
        days = pd.bdate_range("2027-01-04", "2027-02-26")
        flat_prices(days).check_calendar()
        with self.assertRaises(CalendarError):
            flat_prices(days.drop(pd.Timestamp("2027-02-10"))).check_calendar()
        self.assertNotIn(pd.Timestamp("2027-01-26"), flat_prices(days).close.index)


class CorporateActionTests(unittest.TestCase):
    sessions = pd.bdate_range("2027-01-04", periods=60)
    ex = date(2027, 1, 25)

    def settle(self, after: float, actions: list[Action], before: float = 100.0) -> dict:
        prices = flat_prices(self.sessions)
        prices.open.loc[:, "K1"] = prices.close.loc[:, "K1"] = before
        prices.open.loc["2027-01-25":, "K1"] = prices.close.loc["2027-01-25":, "K1"] = after
        return drift.settle({"session": "2027-01-13"}, "K1", prices, actions)["normal"]

    def test_bonus_is_neutral_whether_prices_are_raw_or_adjusted(self) -> None:
        for factor in (2.0, 1.5, 1.1):  # 1.1 moves the price only 9%, too little for a gap check alone
            bonus = [Action(self.ex, "shares", factor)]
            for after in (100.0 / factor, 100.0):
                leg = self.settle(after, bonus)
                self.assertEqual(leg["status"], "ok")
                self.assertAlmostEqual(leg["gross"], 0.0)

    def test_unclear_cases_wait_for_a_person(self) -> None:
        self.assertEqual(self.settle(70.0, [Action(self.ex, "shares", 2.0)])["status"], "review")
        self.assertEqual(self.settle(95.0, [Action(self.ex, "other", 0.0, "Rights 1:5")])["status"], "review")
        self.assertEqual(self.settle(80.0, [])["status"], "review")
        both = [Action(self.ex, "shares", 2.0), Action(self.ex, "dividend", 5.0)]
        self.assertEqual(self.settle(50.0, both)["status"], "review")

    def test_dividend_is_part_of_the_return(self) -> None:
        leg = self.settle(97.0, [Action(self.ex, "dividend", 3.0)])
        self.assertAlmostEqual(leg["gross"], 0.0)
        self.assertAlmostEqual(leg["price_only"], -0.03)
        self.assertEqual(self.settle(75.0, [Action(self.ex, "dividend", 25.0)])["status"], "ok")  # large special dividend

    def test_only_holders_before_the_ex_date_are_paid(self) -> None:
        for day, paid in (("2027-01-14", 0.0), ("2027-01-15", 3.0), ("2027-02-12", 3.0), ("2027-02-15", 0.0)):
            leg = self.settle(100.0, [Action(date.fromisoformat(day), "dividend", 3.0)])
            self.assertEqual((leg["entry_session"], leg["exit_session"]), ("2027-01-14", "2027-02-12"))
            self.assertEqual(leg["dividends"], paid, day)

    def test_reaction_on_an_ex_date_is_corrected(self) -> None:
        prices = flat_prices(self.sessions)
        prices.close.loc["2027-01-13":, "K1"] = 52.5  # +5% after a 1:1 bonus
        event = {"symbol": "A", "period": SEASON, "published_at": ist("2027-01-12T20:00").isoformat()}
        universe = {"companies": {"A": {"key": "K1", "covered": True}}}
        now = ist("2027-01-13T19:00")
        good = drift.decide(event, universe, prices, BARS, now, [Action(date(2027, 1, 13), "shares", 2.0)])
        self.assertAlmostEqual(good["reaction"], 0.05)  # the raw -47.5% doesn't shift the average either
        odd = drift.decide(event, universe, prices, BARS, now, [Action(date(2027, 1, 13), "other", 0.0)])
        self.assertEqual(odd["status"], "unclear_action")

    def test_momentum_ignores_a_split(self) -> None:
        sessions = pd.bdate_range("2026-01-01", periods=280)
        prices = flat_prices(sessions)
        prices.close.iloc[100:, 0] = 60.0
        position = len(prices.close) - 1
        split = [Action(prices.close.index[100].date(), "shares", 2.0)]
        self.assertAlmostEqual(drift.own_momentum(prices, "K1", position, []), -0.4)
        self.assertAlmostEqual(drift.own_momentum(prices, "K1", position, split), 0.2)

    def test_documented_answer_is_read(self) -> None:
        dividend = {"name": "Dividend", "expiry_date": "14 Aug 2025", "amount": 5.5, "ratio": None, "event_details": [
            {"name": "Announcement date", "value": "25 Apr 2025"}, {"name": "Ex dividend date", "value": "14 Aug 2025"}]}
        rows = [dividend, dividend, {"name": "Bonus", "expiry_date": "01 Sep 2025", "ratio": "1:2"},
                {"name": "Split", "expiry_date": "02 Sep 2025", "ratio": "1:5"}, {"name": "Rights", "expiry_date": "03 Sep 2025", "ratio": "1:5"},
                {"name": "Bonus", "expiry_date": "04 Sep 2025", "ratio": None}]
        found = [(a.ex_date.day, a.kind, a.value) for a in parse_upstox({"status": "success", "data": rows})]
        self.assertEqual(found, [(14, "dividend", 5.5), (1, "shares", 1.5), (2, "shares", 5.0), (3, "other", 0.0), (4, "other", 0.0)])


class SameDayTests(unittest.TestCase):
    sessions = pd.bdate_range("2027-01-04", periods=20)
    universe = {"companies": {"A": {"key": "K1", "covered": True}}}

    def decide(self, published: str, own=None, index=None, source: str = "exchange", close: float | None = None) -> dict:
        event = {"symbol": "A", "period": SEASON, "published_at": ist(published).isoformat(), "time_source": source,
                 "time_precision": drift.time_precision(published)}
        prices = flat_prices(self.sessions)
        last = close or (float(own["close"].iloc[-1]) if own is not None else 100.0)  # the official close of that day
        prices.close.loc[:"2027-01-12", "K1"], prices.close.loc["2027-01-13":, "K1"] = last, 1.02 * last
        return drift.decide(event, self.universe, prices, BARS, ist("2027-01-13T19:00"), [], own, index)

    def test_shortened_feed_is_unknown_not_a_different_answer(self) -> None:
        """The reviewer's case: -2% for the full day looked like +5% without its last 90 minutes."""
        full, flat = minute_bars("2027-01-12", {"13:30": 105.0, "14:30": 98.0}), minute_bars("2027-01-12", {})
        good = self.decide("2027-01-12T13:00:20", full, flat)
        self.assertAlmostEqual(good["reaction_same_day"], 0.98 * 1.02 - 1.005)
        for cut in (6, 90, 200):
            for own, index, status in ((full[:-cut], flat, "incomplete"), (full, flat[:-cut], "index_incomplete")):
                out = self.decide("2027-01-12T13:00:20", own, index, close=98.0)
                self.assertEqual((out["same_day_status"], out["after_minute_status"]), (status, status))
                self.assertEqual((out["reaction_same_day"], out["strong_same_day"], out["strong_after_minute"]), (None, None, None))
                self.assertEqual(out["reaction"], good["reaction"])  # the main rule doesn't use minutes

    def test_untrustworthy_sessions(self) -> None:
        good = minute_bars("2027-01-12", {"13:30": 105.0})
        silent = good.assign(volume=good["volume"].where(good.index < ist("2027-01-12T14:00"), 0.0))  # old price repeated to the close
        hole = good[(good.index < ist("2027-01-12T10:00")) | (good.index >= ist("2027-01-12T10:16"))]
        shifted = good.set_axis(good.index + pd.Timedelta(days=1))
        broken = good.copy()
        broken.iloc[100, 1] = np.nan
        cases = {
            "incomplete": [silent, hole, good[16:]], "stale": [good.assign(volume=0.0)], "close_differs": [good.assign(close=good["close"] * 1.02)],
            "bad_times": [shifted, good.tz_localize(None), good[::-1], pd.concat([good, good[-1:]]), good.set_axis(good.index + pd.Timedelta(seconds=30))],
            "bad_prices": [broken, good.assign(open=0.0)], "no_minutes": [None, good[:0]],
        }
        self.assertEqual(drift.session_minutes(good, date(2027, 1, 12), 105.0)[0], "ok")
        for status, examples in cases.items():
            for number, bars in enumerate(examples):
                self.assertEqual(drift.session_minutes(bars, date(2027, 1, 12), 105.0)[0], status, f"{status} {number}")
        self.assertEqual(drift.session_minutes(good, date(2027, 1, 12), np.nan)[0], "close_differs")

    def test_untrustworthy_index(self) -> None:
        day, good = date(2027, 1, 12), minute_bars("2027-01-12", {"13:30": 101.0}).assign(volume=0.0)
        frozen = good.copy()
        frozen.loc[ist("2027-01-12T14:00"):, "close"] = 101.0
        brief = good.copy()
        brief.loc[ist("2027-01-12T14:00"):ist("2027-01-12T14:05"), "close"] = 101.5
        for bars, status in ((good, "ok"), (brief, "ok"), (good.drop(good.index[50:55]), "ok"), (good.drop(good.index[50:56]), "incomplete"),
                             (good[:-1], "incomplete"), (frozen, "stale")):
            self.assertEqual(drift.session_minutes(bars, day)[0], status)

    def test_quiet_but_trading_share_is_accepted_and_auction_bars_are_ignored(self) -> None:
        good = minute_bars("2027-01-12", {"13:30": 105.0})
        self.assertEqual(drift.session_minutes(good[::10], date(2027, 1, 12), 105.0)[0], "ok")
        late = pd.date_range("2027-01-12 15:30", periods=11, freq="1min", tz=IST)
        auction = pd.DataFrame({"open": 90.0, "close": 90.0, "volume": 5.0}, index=late)
        status, bars = drift.session_minutes(pd.concat([good, auction]), date(2027, 1, 12), 105.0)
        self.assertEqual((status, len(bars)), ("ok", 375))

    def test_results_during_the_closing_auction_are_unknown(self) -> None:
        bars = minute_bars("2027-01-12", {})
        for clock, status in (("15:29:59", "ok"), ("15:30:00", "closing_auction"), ("15:49:59", "closing_auction"), ("15:50:00", "outside_hours")):
            self.assertEqual(self.decide(f"2027-01-12T{clock}", bars, bars)["same_day_status"], status)

    def test_only_the_move_after_the_announcement_counts(self) -> None:
        # +10% in the bar before the announcement, +5% afterwards.
        own = minute_bars("2027-01-12", {"12:59": 110.0, "13:02": 115.5})
        flat = minute_bars("2027-01-12", {})
        out = self.decide("2027-01-12T13:00:20", own, flat)
        self.assertEqual(out["same_day_status"], "ok")
        self.assertAlmostEqual(out["reaction_same_day"], 1.05 * 1.02 - 1.005)
        self.assertTrue(out["strong_same_day"])
        self.assertFalse(out["strong"])  # the primary rule is untouched
        rising = minute_bars("2027-01-12", {"14:00": 105.0})
        self.assertAlmostEqual(self.decide("2027-01-12T13:00:20", own, rising)["reaction_same_day"], 1.05 * 1.02 - 1.05 * 1.005)

    def test_early_move_in_the_gap_is_counted_by_one_start_and_not_the_other(self) -> None:
        # Everything happens in the minute of the announcement, before 13:00:50.
        own, flat = minute_bars("2027-01-12", {"13:00": 110.0}), minute_bars("2027-01-12", {})
        out = self.decide("2027-01-12T13:00:50", own, flat)
        self.assertAlmostEqual(out["reaction_same_day"], 1.10 * 1.02 - 1.005)
        self.assertAlmostEqual(out["reaction_after_minute"], 1.02 - 1.005)
        self.assertEqual((out["strong_same_day"], out["strong_after_minute"]), (True, False))
        timing = out["same_day_timing"]
        self.assertEqual((timing["gap_seconds"], timing["base_age_seconds"], timing["missed_seconds"]), (50, [50, 110], 10))
        self.assertAlmostEqual(timing["base_price"], 100, places=5)
        self.assertAlmostEqual(timing["after_price"], 110, places=5)
        self.assertEqual(timing["time_uncertainty_seconds"], 0)

    def test_time_without_seconds_allows_for_the_whole_minute(self) -> None:
        own, flat = minute_bars("2027-01-12", {"13:00": 110.0}), minute_bars("2027-01-12", {})
        out = self.decide("2027-01-12T13:00", own, flat)
        timing = out["same_day_timing"]
        self.assertEqual((timing["time_uncertainty_seconds"], timing["missed_seconds"], timing["base_age_seconds"]), (59, 60, [0, 119]))
        self.assertAlmostEqual(out["reaction_after_minute"], 1.02 - 1.005)
        exact = self.decide("2027-01-12T13:00:00", own, flat)
        timing = exact["same_day_timing"]
        self.assertEqual((timing["time_uncertainty_seconds"], timing["missed_seconds"], timing["base_age_seconds"]), (0, 0, [0, 60]))
        self.assertAlmostEqual(exact["reaction_after_minute"], 1.10 * 1.02 - 1.005)  # the 13:00 bar began after it

    def test_late_start_uses_the_market_from_the_same_minute(self) -> None:
        own = minute_bars("2027-01-12", {"13:08": 105.0})
        own = own[(own.index < ist("2027-01-12T13:00")) | (own.index >= ist("2027-01-12T13:07"))]
        market = minute_bars("2027-01-12", {"13:03": 101.0, "14:00": 102.01})
        out = self.decide("2027-01-12T13:00:20", own, market)
        self.assertEqual(out["same_day_timing"]["missed_seconds"], 400)
        self.assertAlmostEqual(out["reaction_after_minute"], 1.05 * 1.02 - 1.01 * 1.005)

    def test_later_start_keeps_the_whole_first_minute(self) -> None:
        own, flat = minute_bars("2027-01-12", {"13:01": 110.0}), minute_bars("2027-01-12", {})
        out = self.decide("2027-01-12T13:00:20", own, flat)
        self.assertAlmostEqual(out["same_day_timing"]["after_price"], 100, places=5)  # where that minute opened, not where it closed
        self.assertAlmostEqual(out["reaction_after_minute"], 1.10 * 1.02 - 1.005)

    def test_no_trade_after_the_announcement_is_unknown(self) -> None:
        bars = minute_bars("2027-01-12", {})
        out = self.decide("2027-01-12T15:29:30", bars, bars)
        self.assertEqual((out["same_day_status"], out["after_minute_status"], out["strong_after_minute"]), ("ok", "no_clean_start", None))

    def test_after_hours_equals_the_primary(self) -> None:
        for source in ("exchange", "news"):
            out = self.decide("2027-01-12T18:00:00", source=source)
            self.assertEqual((out["same_day_status"], out["after_minute_status"]), ("outside_hours", "outside_hours"))
            self.assertAlmostEqual(out["reaction_same_day"], out["reaction"])
            self.assertAlmostEqual(out["reaction_after_minute"], out["reaction"])

    def test_doubtful_data_is_left_out_not_guessed(self) -> None:
        bars = minute_bars("2027-01-12", {})
        quiet = bars[(bars.index.hour < 11) | (bars.index.hour > 13)]
        for args, status in (((bars, bars, "news"), "unreliable_time"), ((None, bars), "no_minutes"), ((bars, None), "index_no_minutes"),
                             ((quiet, bars), "incomplete")):
            out = self.decide("2027-01-12T13:00:00", *args)
            self.assertEqual((out["same_day_status"], out["strong_same_day"], out["status"]), (status, None, "ok"))
        self.assertEqual(self.decide("2027-01-12T09:15:30", bars, bars)["same_day_status"], "no_clean_base")


class RegistrationTests(TempCase):
    now = ist("2027-01-04T08:00")

    def test_published_power_figures_belong_to_this_code(self) -> None:
        saved = json.loads((fingerprint.ROOT / "research_log/results_drift_power.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["design"], json.loads(json.dumps(DESIGN)))
        self.assertEqual(saved["code"], fingerprint.code_fingerprint())  # if this fails, rerun results_drift_power.py

    def test_changed_calculation_is_caught_and_can_only_be_amended_openly(self) -> None:
        app.register(self.journal, self.now, "abc")
        changed = {**fingerprint.code_fingerprint(), "src/experiment/results_drift.py": "different"}
        with patch.object(app, "code_fingerprint", return_value=changed):
            with self.assertRaisesRegex(JournalError, "src/experiment/results_drift.py"):
                app.report(self.journal, self.now)
            self.assertRaises(ValueError, app.amend, self.journal, "fix", self.now, "def")
            app.amend(self.journal, "Corrected the delayed trade", self.now, "def")
            self.assertEqual(app.report(self.journal, self.now)["amendments"], ["Corrected the delayed trade"])
        self.assertRaises(JournalError, app.report, self.journal, self.now)  # the old code is no longer accepted
        with patch.dict(DESIGN, {"minimum_strong": 1}):
            self.assertRaises(JournalError, app.amend, self.journal, "Lower the bar a little", self.now, "def")

    def test_tax_rates_can_be_added_but_not_edited(self) -> None:
        app.register(self.journal, self.now, "abc")
        rows = fingerprint.rate_rows()
        with patch.object(app, "rate_rows", return_value=rows + [["2027-04-01", {"stt": 0.002}]]):
            app.registration(self.journal)
        with patch.object(app, "rate_rows", return_value=[["2027-01-01", {"stt": 0.0}]]), self.assertRaises(JournalError):
            app.registration(self.journal)

    def test_fingerprint_sees_every_calculation_file_but_not_rates_or_line_endings(self) -> None:
        for name in fingerprint.FILES:
            target = self.folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((fingerprint.ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
        base = fingerprint.code_fingerprint(self.folder)
        self.assertEqual(base, fingerprint.code_fingerprint())
        for name in fingerprint.FILES:
            target = self.folder / name
            original = target.read_bytes()
            target.write_bytes(original.replace(b"\n", b"\r\n"))
            self.assertEqual(fingerprint.code_fingerprint(self.folder), base)
            target.write_bytes(original + b"\nX = 1\n")
            self.assertNotEqual(fingerprint.code_fingerprint(self.folder)[name], base[name])
            target.write_bytes(original)
        rates = self.folder / "src/risk/india_charges.py"
        rates.write_bytes(rates.read_bytes().replace(b"stt=0.001,", b"stt=0.002,"))
        self.assertEqual(fingerprint.code_fingerprint(self.folder), base)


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
        times = iter([ist("2027-01-14T09:10")] * 3 + [ist("2027-01-14T09:16")] * 2)
        self.assertEqual(app.daily(self.journal, FakeSource(prices), lambda: next(times))["late"], 1)

    def test_missing_actions_wait_and_then_count_as_late(self) -> None:
        app.add_events(self.journal, [self.row], self.now)
        source = FakeSource(flat_prices(pd.bdate_range("2027-01-04", "2027-01-13")), actions={"K1": PriceError("down")})
        early, late = ist("2027-01-14T08:00"), ist("2027-01-14T10:00")
        self.assertEqual(app.daily(self.journal, source, lambda: early)["no_actions"], 1)
        self.assertEqual(self.journal.read("decision"), {})
        self.assertEqual(app.daily(self.journal, source, lambda: late)["late"], 1)

    def test_time_is_kept_as_written(self) -> None:
        for symbol, text, precision in (("A", "2027-01-12T13:00+05:30", "minute"), ("B", "2027-01-12T13:00:00+05:30", "second"),
                                        ("C", "2027-01-12 13:00:00.250+05:30", "second"), ("D", "2027-01-12T07:30Z", "minute")):
            if symbol in self.journal.read("universe")[SEASON]["companies"]:
                self.assertEqual(app.add_events(self.journal, [{**self.row, "symbol": symbol, "published_at": text}], self.now), {})
                event = self.journal.read("event")[f"{SEASON}|{symbol}"]
                self.assertEqual((event["published_text"], event["time_precision"]), (text, precision))
            self.assertEqual(drift.time_precision(text), precision)
        for text in ("2027-01-12T13+05:30", "2027-01-12"):
            self.assertIn(drift.time_precision(text), ("hour", "day"))
        refused = app.add_events(self.journal, [{**self.row, "published_at": "2027-01-12T13+05:30"}], self.now)
        self.assertIn("only a date or an hour", list(refused.values())[0])
        self.assertEqual(drift.same_day_moves({"published_at": "2027-01-12T13:00:00+05:30", "time_source": "exchange"}, None, None)["before"],
                         "unreliable_time")  # a record without its precision is never assumed exact

    def test_same_day_minutes_reach_the_decision(self) -> None:
        row = {**self.row, "published_at": "2027-01-12T13:00:00+05:30", "time_source": "Exchange"}
        app.add_events(self.journal, [row], self.now)
        day = date(2027, 1, 12)
        prices = flat_prices(pd.bdate_range("2027-01-04", "2027-01-13"))
        prices.close.loc["2027-01-12":, "K1"] = 106.0
        source = FakeSource(prices, minutes={
            ("K1", day): minute_bars("2027-01-12", {"13:05": 106.0}), (app.MARKET_INDEX, day): minute_bars("2027-01-12", {})})
        app.daily(self.journal, source, lambda: ist("2027-01-14T08:00"))
        decision = self.journal.read("decision")[f"{SEASON}|A"]
        self.assertAlmostEqual(decision["reaction_same_day"], 0.06)
        self.assertEqual((decision["strong"], decision["strong_same_day"]), (False, True))

    def test_split_correction_changes_only_the_split(self) -> None:
        leg = {"status": "review", "entry": 100.0, "exit": 55.0, "gross": -0.45, "dividends": 0.0, "entry_session": "2027-01-14", "exit_session": "2027-02-11"}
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
        small = patch.dict(DESIGN, {"universe_size": 60, "covered_companies": 10, "resamples": 1000, "minimum_strong": 5,
                                     "minimum_others": 20, "minimum_strong_weeks": 3})
        small.start()
        self.addCleanup(small.stop)
        rng = np.random.default_rng(3)
        later = patch.dict(CALENDAR.years, {"2028": {"source": "test", "closed": [], "weekend_sessions": []}})
        later.start()
        self.addCleanup(later.stop)
        sessions = pd.bdate_range("2025-10-01", "2028-02-01")
        sessions = sessions[[not CALENDAR.covers(d.date()) or CALENDAR.is_session(d.date()) for d in sessions]]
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
        for day in sessions[(sessions >= "2027-01-04") & (sessions <= "2028-01-31")]:
            morning = datetime.combine(day.date(), time(8), IST)
            if app.final_verdict(self.journal):
                break
            known = [frame.loc[:day - timedelta(days=1)] for frame in prices]
            for period in periods:
                if 1 <= (day.date() - date.fromisoformat(period)).days <= 8 and period not in self.journal.read("universe"):
                    history = {n: pd.DataFrame({"open": known[0][n], "close": known[1][n], "volume": 1e5}) for n in names}
                    app.add_universe(self.journal, period, {n: n for n in names}, history, morning)
            if any(app.waiting(self.journal)):
                app.daily(self.journal, FakeSource(Prices(*known)), lambda: morning)
            if day.date() in evenings:
                refused = app.add_events(self.journal, evenings[day.date()], datetime.combine(day.date(), time(21), IST))
                self.assertEqual(refused, {})
        self.journal.verify()
        return app.report(self.journal, ist("2028-01-31T09:00"))

    def test_thin_season_is_not_counted(self) -> None:
        with patch.object(drift, "evidence_problems", side_effect=lambda f, n: {"x": ["thin"]} if set(f["season"]) == {"2027-03-31"} else {}):
            out = self.run_seasons(0.004)
        self.assertEqual((out["finished"], out["counted"]), (4, 3))
        self.assertEqual(list(out["result"]), ["checkpoint", "decision", "seasons_used"])  # still only the hidden two-season check

    def test_planted_drift_passes(self) -> None:
        out = self.run_seasons(0.004)
        self.assertEqual((out["finished"], out["counted"]), (4, 4))
        self.assertEqual(sum(s["events"] for s in out["seasons"].values()), 240)
        self.assertEqual(out["result"]["decision"], "pass to extended paper trading")
        self.assertGreater(out["result"]["primary"]["advantage"], 0.03)

    def test_reversal_stops_after_two_seasons_without_showing_figures(self) -> None:
        out = self.run_seasons(-0.002)
        self.assertEqual(out["result"], {"checkpoint": "2", "decision": "stop: no effect", "seasons_used": ["2026-12-31", "2027-03-31"]})
        self.assertTrue(out["ended"])
        self.assertNotIn("advantage", json.dumps([out, self.journal.read("verdict")], default=str))


if __name__ == "__main__":
    unittest.main()

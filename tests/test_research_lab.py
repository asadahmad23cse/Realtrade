"""The research tools must reject noise, find a real edge, and catch a planted leak."""

import io
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from src.data.crypto_history import as_of, klines_to_frame, parse_open_interest
from src.data.nse_history import adjust_for_actions, parse_bhavcopy
from src.data.nse_actions import parse_purpose
from src.research import experiment_log
from src.research.portfolio_backtest import assert_causal, newey_west_t, run, summarise
from src.research.validation import ResearchValidator


def market(days=750, assets=30, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2020-01-01", periods=days)
    cols = [f"S{i}" for i in range(assets)]
    night = pd.DataFrame(rng.normal(0, 0.006, (days, assets)), idx, cols)
    day = pd.DataFrame(rng.normal(0, 0.012, (days, assets)), idx, cols)
    return night, (1 + night) * (1 + day) - 1, rng


def long_short(score):
    rank = score.rank(axis=1, pct=True)
    w = (rank > 0.8).astype(float) - (rank <= 0.2).astype(float)
    return w / w.abs().sum(axis=1).iloc[0]


def archive(text):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("data.csv", text)
    return buf.getvalue()


class BacktesterTests(unittest.TestCase):
    def test_hand_worked_trade(self):
        idx = pd.bdate_range("2024-01-01", periods=3)
        w = pd.DataFrame({"A": [1.0, np.nan, np.nan]}, idx)
        night = pd.DataFrame({"A": [0.0, 0.10, 0.05]}, idx)
        total = pd.DataFrame({"A": [0.0, 1.10 * 1.02 - 1, 1.05 * 1.01 - 1]}, idx)
        out = run(w, night, total, 0.001)
        # Decided on day 0, bought at day 1's open: the 10% overnight gap is missed.
        self.assertAlmostEqual(out.gross.iloc[1], 0.02)
        self.assertAlmostEqual(out.net.iloc[1], 0.999 * 1.02 - 1)
        self.assertAlmostEqual(out.net.iloc[2], 1.05 * 1.01 - 1)

    def test_cost_is_charged_on_both_sides(self):
        idx = pd.bdate_range("2024-01-01", periods=4)
        flat = pd.DataFrame({"A": [0.0] * 4}, idx)
        out = run(pd.DataFrame({"A": [1.0, 0.0, np.nan, np.nan]}, idx), flat, flat, 0.002)
        self.assertAlmostEqual(out.net.sum(), -0.004)

    def test_delisted_holding_takes_the_loss(self):
        idx = pd.bdate_range("2024-01-01", periods=10)
        total = pd.DataFrame({"A": [0.0, 0.0] + [np.nan] * 8}, idx)
        w = pd.DataFrame({"A": [1.0] + [np.nan] * 9}, idx)
        out = run(w, total, total, 0.0, delist_return=-0.3, delist_after=3)
        self.assertEqual(out.delisted, 1)
        self.assertAlmostEqual((1 + out.net).prod() - 1, -0.3)
        self.assertEqual(out.exposure.iloc[-1], 0.0)

    def test_random_signals_are_rejected_at_the_expected_rate(self):
        false_alarms = 0
        for seed in range(100):
            night, total, rng = market(days=400, assets=20, seed=seed)
            w = long_short(pd.DataFrame(rng.normal(size=total.shape), total.index, total.columns))
            false_alarms += abs(newey_west_t(run(w, night, total, 0.0).net)) > 1.96
        self.assertLess(false_alarms, 13)  # 5 expected

    def test_real_edge_is_found_and_costs_reduce_it(self):
        night, total, rng = market()
        edge = pd.DataFrame(rng.normal(size=total.shape), total.index, total.columns)
        total = (1 + total) * (1 + 0.002 * edge.shift(1).fillna(0)) - 1
        free, paid = (run(long_short(edge), night, total, c).net for c in (0.0, 0.0005))
        self.assertGreater(newey_west_t(free), 4)
        self.assertLess(paid.mean(), free.mean())

    def test_same_day_information_earns_nothing(self):
        """Peeking at the day's own return must not pay, because trades happen the next day."""
        night, total, _ = market()
        self.assertLess(abs(newey_west_t(run(long_short(total), night, total, 0.0).net)), 2.6)

    def test_planted_leak_is_caught(self):
        _, total, _ = market(days=200)
        assert_causal(lambda d: d["ret"].rolling(10).mean(), {"ret": total})
        for leaky in (lambda d: d["ret"].shift(-1), lambda d: d["ret"] - d["ret"].mean()):
            with self.assertRaises(AssertionError):
                assert_causal(leaky, {"ret": total})


class DeflatedSharpeTests(unittest.TestCase):
    def test_false_positive_rate_for_best_of_many(self):
        rng = np.random.default_rng(1)
        passed = 0
        for _ in range(200):
            trials = rng.normal(0, 0.01, (504, 50))
            best = (trials.mean(0) / trials.std(0)).max() * np.sqrt(252)
            passed += ResearchValidator.deflated_sharpe(best, 50, 504)["is_significant"]
        self.assertLess(passed / 200, 0.10)

    def test_one_trial_works_and_more_trials_raise_the_bar(self):
        one = ResearchValidator.deflated_sharpe(1.5, 1, 1260)
        many = ResearchValidator.deflated_sharpe(1.5, 500, 1260)
        self.assertTrue(one["is_significant"])
        self.assertGreater(many["p_value"], one["p_value"])


class DataTests(unittest.TestCase):
    def test_unfinished_candle_is_dropped(self):
        rows = [[0, "1", "2", "1", "2", "5", 299_999], [300_000, "2", "3", "2", "3", "5", 599_999]]
        frame = klines_to_frame(rows, now_ms=400_000)
        self.assertEqual(len(frame), 1)
        self.assertEqual(frame.index[0], pd.Timestamp(300_000, unit="ms", tz="UTC"))

    def test_as_of_never_looks_ahead_and_never_goes_stale(self):
        t = pd.date_range("2024-01-01", periods=5, freq="h", tz="UTC")
        known = pd.DataFrame({"x": [7.0]}, pd.DatetimeIndex([t[1]], name="known_at"))
        got = as_of(t, known, "2h")["x"].tolist()
        self.assertTrue(np.isnan(got[0]))
        self.assertEqual(got[1:4], [7.0, 7.0, 7.0])
        self.assertTrue(np.isnan(got[4]))

    def test_open_interest_is_only_known_after_publication(self):
        raw = archive("create_time,symbol,sum_open_interest\n2024-01-01 00:00:00,BTCUSDT,100\n")
        self.assertEqual(parse_open_interest(raw).index[0], pd.Timestamp("2024-01-01 00:05", tz="UTC"))

    def test_both_nse_formats(self):
        old = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\nABC,EQ,1,2,1,2,2,1,10,20,x,1,INE1,\nABC,GS,1,2,1,2,2,1,10,20,x,1,INE1,\n"
        new = "ISIN,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol,TtlTrfVal\nINE1,ABC,EQ,1,2,1,2,10,20\n"
        for text in (old, new):
            frame = parse_bhavcopy(archive(text), date(2024, 1, 1))
            self.assertEqual((len(frame), frame["close"].iloc[0]), (1, 2))

    def test_stated_actions_are_removed_but_a_crash_is_kept(self):
        d = pd.bdate_range("2024-01-01", periods=3)
        def stock(name, close, open_):
            return pd.DataFrame({"date": d, "symbol": name, "open": open_, "close": close})
        actions = pd.DataFrame({"symbol": ["BONUS", "PAYER", "CUTOFF"], "ex_date": [d[1]] * 3, "factor": [0.5, 1.0, 1.0],
                                "dividend": [0.0, 5.0, 0.0], "scheme": [0.0] * 3, "unclear": [0.0, 0.0, 1.0]})
        frame = adjust_for_actions(pd.concat([
            stock("BONUS", [100, 51, 52], [100, 50.2, 51]),
            stock("PAYER", [100, 95, 95], [100, 95, 95]),
            stock("CUTOFF", [100, 20.2, 20], [100, 20.1, 20]),
            stock("CRASH", [100, 50, 49], [100, 50, 50]),
        ]), actions)
        day1 = frame[frame["date"] == d[1]].set_index("symbol")["ret"]
        self.assertAlmostEqual(day1["BONUS"], 0.02)
        self.assertAlmostEqual(day1["PAYER"], 0.0)
        self.assertAlmostEqual(day1["CUTOFF"], 0.01)
        self.assertAlmostEqual(day1["CRASH"], -0.5)

    def test_bulletin_wording(self):
        for text, factor, cash in (
            ("BONUS 1:3", 0.75, 0), ("BON 1:1/SPLIT RS.10TORS.2", 0.1, 0), ("FVSPLT FRM RS 10 TO RE 1", 0.1, 0),
            ("AGM/ DIV - RS 6 PER SHARE", 1, 6), ("RIGHTS 22:63@PRMRS3.60/-", 1, 0), ("INTERIM DIVIDEND", 1, 0),
            ("FVSPLTFRM100TO1", 0.01, 0), ("BONUS1:1/FV SPL-RS10TORS5", 0.25, 0), ("SPL DIV RS 500 PER SHARE", 1, 500), ("INTDV/SPDV - RS 75 & 25", 1, 100), ("AGM/DIV&SPLDV-RS1.5 & 1", 1, 2.5), ("DVR SCHEME RS 5", 1, 0), ("FV SPLT FRM RS 418.18 TO", 1, 0), ("SCH AGMT-BONUS NCRPS46:1", 1, 0),
        ):
            got = parse_purpose(text)
            self.assertAlmostEqual(got["bonus"] * got["split"], factor, msg=text)
            self.assertAlmostEqual(got["dividend"], cash, msg=text)
        for cut_off in ("FV SPLT FRM RS 10/- TO RS", "AGM/DIV-RS 29.50/BONUS"):
            self.assertEqual(parse_purpose(cut_off)["unclear"], 1.0)


class ExperimentLogTests(unittest.TestCase):
    def test_failures_count_and_repeats_do_not(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "log.jsonl"
            for window in (5, 10, 10):
                experiment_log.record("momentum", {"window": window}, {"sharpe": -1}, path=path)
            self.assertEqual(len(experiment_log.read(path)), 3)
            self.assertEqual(experiment_log.distinct_trials("momentum", path), 2)


if __name__ == "__main__":
    unittest.main()

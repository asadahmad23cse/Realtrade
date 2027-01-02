"""The quant terminal's calculations: no use of later prices, honest track records, and backtests that add up."""

from __future__ import annotations

import json
import unittest
from functools import lru_cache

import numpy as np
import pandas as pd

from src.dashboard.terminal import quant


@lru_cache(maxsize=4)
def walk(n: int = 620, seed: int = 3, drift: float = 0.0004) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.015, n)))
    opened = close * np.exp(rng.normal(0, 0.004, n))
    high, low = np.maximum(close, opened) * 1.006, np.minimum(close, opened) * 0.994
    return pd.DataFrame({"Open": opened, "High": high, "Low": low, "Close": close, "Volume": rng.integers(50_000, 200_000, n).astype(float)},
                        index=pd.bdate_range(end="2026-12-31", periods=n))


@lru_cache(maxsize=2)
def worked(n: int = 620):
    feats = quant.features(walk(n), quant.MIN_SIGNAL)
    return feats, quant.signal_history(feats)


class SignalTests(unittest.TestCase):
    def test_a_past_signal_never_changes_when_later_days_arrive(self) -> None:
        whole = worked()[1]
        before = quant.signal_history(quant.features(walk().iloc[:-45], quant.MIN_SIGNAL))
        pd.testing.assert_frame_equal(before, whole.loc[before.index], rtol=1e-6)

    def test_a_changed_future_does_not_change_the_past(self) -> None:
        other = walk().copy()
        other.iloc[-30:, :4] *= 3
        changed = quant.signal_history(quant.features(other, quant.MIN_SIGNAL))
        day = other.index[-31]
        pd.testing.assert_series_equal(changed.loc[:day, "score"], worked()[1].loc[:day, "score"], rtol=1e-6)

    def test_short_or_flat_history_is_refused_not_guessed(self) -> None:
        with self.assertRaises(ValueError):
            quant.features(walk().iloc[:200], quant.MIN_SIGNAL)
        flat = walk().copy()
        flat.loc[:, ["Open", "High", "Low", "Close"]] = 50.0
        with self.assertRaises(ValueError):
            quant.features(flat, quant.MIN_SIGNAL)

    def test_record_counts_only_separate_finished_cases(self) -> None:
        bars = walk()
        history = pd.DataFrame({"score": 1.0, "side": 1}, index=bars.index)
        record = quant.track_record(bars, history, 1)
        self.assertEqual(record["count"], int(np.ceil((len(bars) - quant.HOLD - 1) / quant.HOLD)))
        self.assertLess(record["low"], record["rate"])
        self.assertGreater(record["high"], record["rate"])

    def test_return_after_a_signal_starts_at_the_next_open(self) -> None:
        bars = walk()
        self.assertAlmostEqual(quant.after(bars, 5).iloc[10], bars["Open"].iloc[16] / bars["Open"].iloc[11] - 1)


class BacktestTests(unittest.TestCase):
    def test_trades_multiply_to_the_line(self) -> None:
        out = quant.backtest(walk(), *worked())
        self.assertEqual({r["id"] for r in out["rules"]}, set(quant.STRATEGIES))
        for rule in out["rules"]:
            self.assertEqual(len(rule["line"]), len(out["times"]))
            if rule["trades"] <= len(rule["log"]):
                together = np.prod([1 + t["result"] for t in rule["log"]])
                self.assertAlmostEqual(together, 1 + rule["total"], delta=0.02 * together, msg=rule["id"])

    def test_a_rule_that_never_buys_earns_nothing(self) -> None:
        feats, history = worked()
        quiet = history.assign(score=history["score"].where(history["score"].isna(), 0.0))
        rule = next(r for r in quant.backtest(walk(), feats, quiet)["rules"] if r["id"] == "quant")
        self.assertEqual((rule["total"], rule["trades"], rule["time_held"]), (0.0, 0, 0.0))


class StatisticsTests(unittest.TestCase):
    def test_variance_ratio_tells_trends_from_reversals(self) -> None:
        noise = np.random.default_rng(1).normal(0, 0.01, 2000)
        trend, back = noise.copy(), noise.copy()
        for i in range(1, len(noise)):
            trend[i] += 0.4 * trend[i - 1]
            back[i] -= 0.4 * back[i - 1]
        self.assertLess(abs(quant.variance_ratio(noise)[1]), 3)
        self.assertGreater(quant.variance_ratio(trend)[1], 3)
        self.assertLess(quant.variance_ratio(back)[1], -3)

    def test_beta_of_a_doubled_index_is_two(self) -> None:
        index = walk()
        close = 100 * (1 + 2 * index["Close"].pct_change().fillna(0)).cumprod()
        figures = quant.statistics(index.assign(Close=close), [[int(t.timestamp()), float(v)] for t, v in index["Close"].items()])["figures"]
        self.assertAlmostEqual(figures["beta"], 2.0, places=6)
        self.assertAlmostEqual(figures["correlation"], 1.0, places=6)

    def test_indicators_match_known_answers(self) -> None:
        rising = walk().copy()
        close = np.linspace(100, 200, len(rising)) + np.tile([0.0, 0.3], len(rising))[: len(rising)]
        rising = rising.assign(Open=close - 0.1, Close=close, High=close + 0.5, Low=close - 0.5)
        out = quant.indicators(rising)
        self.assertTrue(all(r["reading"] == 1 for r in out["averages"]))
        rows = {r["name"]: r for r in out["momentum"]}
        self.assertEqual(rows["ADX (14), direction"]["reading"], 1)
        self.assertEqual(out["bullish"] + out["bearish"] + out["neutral"], sum(len(out[k]) for k in ("averages", "momentum", "volume")))

    def test_levels_sit_on_the_right_side(self) -> None:
        out = quant.levels(walk())
        self.assertTrue(all(r["price"] > out["close"] for r in out["above"]))
        self.assertTrue(all(r["price"] <= out["close"] for r in out["below"]))
        self.assertAlmostEqual(sum(r["share"] for r in out["profile"]), 1.0)

    def test_everything_is_valid_json(self) -> None:
        json.dumps([quant.study(walk(), None), quant.indicators(walk())], allow_nan=False)


if __name__ == "__main__":
    unittest.main()

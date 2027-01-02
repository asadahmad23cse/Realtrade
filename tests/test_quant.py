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
    def steady(self, prices: list[float], own: list[float], cost: float = 0.0025) -> dict:
        days = pd.bdate_range(end="2026-12-31", periods=len(prices))
        return quant.account(pd.Series(prices, index=days, dtype=float), pd.Series(own, index=days, dtype=float), cost)

    def check(self, out: dict) -> None:
        """Finished trades and the one still held must explain the whole line, to the last digit."""
        together = float(np.prod([1 + t["result"] for t in out["log"]]))
        self.assertAlmostEqual(together, 1 + out["total"], places=12)
        self.assertAlmostEqual((1 + out["realised"]) * (1 + (out["unrealised"] or 0.0)), 1 + out["total"], places=12)
        self.assertEqual(out["closed"] + (out["unrealised"] is not None), len(out["log"]))
        self.assertEqual(out["won"], sum(t["result"] > 0 for t in out["log"] if not t["open"]))

    def test_a_held_position_has_one_result_everywhere(self) -> None:
        # The reviewer's case: 100 to 100.40, never sold. The line said +0.14% while the log said -0.12%.
        out = self.steady([100.0, 100.1, 100.2, 100.4], [1, 1, 1, 1])
        self.check(out)
        self.assertAlmostEqual(out["total"], 1.004 * 0.9975 - 1, places=12)
        self.assertEqual((out["unrealised"], out["log"][0]["result"]), (out["log"][0]["result"],) * 2)
        self.assertAlmostEqual(out["if_sold"], 1.004 * 0.9975**2 - 1, places=12)
        self.assertAlmostEqual(out["if_sold"], out["log"][0]["if_sold"], places=12)
        self.assertGreater(out["total"], 0)
        self.assertLess(out["if_sold"], 0)
        self.assertEqual((out["closed"], out["won"], out["realised"]), (0, 0, 0.0))  # nothing finished, so nothing was won

    def test_a_sold_position_pays_both_sides_once(self) -> None:
        out = self.steady([100.0, 104.0, 110.0, 50.0], [0, 1, 0, 0])
        self.check(out)
        self.assertAlmostEqual(out["total"], 110 / 104 * 0.9975**2 - 1, places=12)
        self.assertEqual((out["if_sold"], out["unrealised"], out["closed"], out["won"]), (out["total"], None, 1, 1))

    def test_trades_on_the_last_open_are_counted(self) -> None:
        sold = self.steady([100.0, 100.0, 110.0], [1, 1, 0])
        self.check(sold)
        self.assertEqual((sold["closed"], sold["unrealised"]), (1, None))
        self.assertAlmostEqual(sold["total"], 1.1 * 0.9975**2 - 1, places=12)
        bought = self.steady([100.0, 100.0, 110.0], [0, 0, 1])
        self.check(bought)
        self.assertAlmostEqual(bought["total"], -0.0025, places=12)

    def test_each_value_belongs_to_its_own_day(self) -> None:
        jump = self.steady([100.0, 100.0, 150.0, 150.0], [1, 1, 1, 1], cost=0.0)
        self.assertEqual([round(float(v), 9) for v in jump["line"]], [1.0, 1.0, 1.5, 1.5])  # the rise shows on the day of the higher price
        out = quant.backtest(walk(), *worked())
        self.assertEqual(out["times"][-1], int(walk().index[-1].timestamp()))
        self.assertEqual((len(out["times"]), out["to"]), (out["sessions"] + 1, "2026-12-31"))

    def test_every_rule_reconciles_on_random_prices(self) -> None:
        rng = np.random.default_rng(7)
        for _ in range(200):
            n = int(rng.integers(3, 60))
            self.check(self.steady(list(100 * np.exp(np.cumsum(rng.normal(0, 0.03, n)))), list(rng.integers(0, 2, n)), float(rng.uniform(0, 0.01))))
        out = quant.backtest(walk(), *worked())
        self.assertEqual({r["id"] for r in out["rules"]}, set(quant.STRATEGIES))
        for rule in [*out["rules"], out["holding"]]:
            self.assertEqual(len(rule["line"]), len(out["times"]))
            self.assertAlmostEqual((1 + rule["realised"]) * (1 + (rule["unrealised"] or 0.0)), 1 + rule["total"], places=12)

    def test_always_holding_equals_the_benchmark(self) -> None:
        feats, history = worked()
        always = history.assign(score=history["score"].where(history["score"].isna(), 9.0))
        out = quant.backtest(walk(), feats, always)
        rule = next(r for r in out["rules"] if r["id"] == "quant")
        for field in ("total", "if_sold", "sharpe", "max_drawdown", "unrealised", "line"):
            self.assertEqual(rule[field], out["holding"][field], field)
        self.assertIsNone(rule["t_against_holding"])

    def test_a_rule_that_never_buys_earns_nothing(self) -> None:
        feats, history = worked()
        quiet = history.assign(score=history["score"].where(history["score"].isna(), 0.0))
        rule = next(r for r in quant.backtest(walk(), feats, quiet)["rules"] if r["id"] == "quant")
        self.assertEqual((rule["total"], rule["closed"], rule["unrealised"], rule["time_held"]), (0.0, 0, None, 0.0))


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

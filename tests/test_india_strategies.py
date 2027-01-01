"""Stock-selection rules must be causal, and the universe must include companies that later vanish."""

import unittest

import numpy as np
import pandas as pd

from src.research.india_panel import company_ids, liquid_universe, month_ends
from src.research.india_strategies import rules
from src.research.portfolio_backtest import assert_causal


def panel(days=520, stocks=70, seed=3):
    rng = np.random.default_rng(seed)
    idx, cols = pd.bdate_range("2018-01-01", periods=days), [f"S{i}" for i in range(stocks)]
    ret = pd.DataFrame(rng.normal(0.0003, 0.02, (days, stocks)), idx, cols)
    turnover = pd.DataFrame(np.exp(rng.normal(0, 0.3, (days, stocks)) + np.linspace(3, 0, stocks)), idx, cols)
    ret.iloc[400:, 0] = np.nan  # the most traded company is delisted
    turnover.iloc[400:, 0] = np.nan
    return {"ret": ret, "turnover": turnover}


class SelectionTests(unittest.TestCase):
    def test_no_rule_changes_when_later_data_is_removed(self):
        data = panel()
        for name in rules(data, 60):
            def decided(d, name=name):
                # A month is only closed once the next one starts, so compare completed months.
                w = rules(d, 60)[name]()
                return w.loc[w.index < d["ret"].index[-1] - pd.Timedelta(days=32)].reindex(d["ret"].index[:-25])
            full = decided(data)
            for cut in (420, 480):
                part = decided({k: v.iloc[:cut] for k, v in data.items()})
                seen = part.dropna(how="all")
                pd.testing.assert_frame_equal(seen, full.loc[seen.index], obj=name)

    def test_the_causality_check_itself_catches_a_leaky_rule(self):
        data = panel()
        with self.assertRaises(AssertionError):
            assert_causal(lambda d: d["ret"].rolling(5).mean().shift(-5), data)

    def test_vanished_company_is_held_before_it_vanishes_only(self):
        data = panel()
        weights = rules(data, 60)["broad_equal_weight"]().dropna(how="all")
        self.assertTrue((weights.loc[:data["ret"].index[390], "S0"] > 0).all())
        self.assertEqual(weights.loc[data["ret"].index[400]:, "S0"].sum(), 0)

    def test_weights_are_long_only_and_fully_invested(self):
        for name, build in rules(panel(), 60).items():
            rows = build().dropna(how="all")
            self.assertTrue((rows.fillna(0) >= 0).all().all(), name)
            np.testing.assert_allclose(rows.sum(axis=1), 1.0, err_msg=name)

    def test_universe_size_and_month_ends(self):
        data = panel()
        self.assertEqual(liquid_universe(data["turnover"], 20).sum(axis=1).iloc[-1], 20)
        ends = month_ends(data["ret"].index)
        self.assertTrue(((ends + pd.offsets.BDay(1)).month != ends.month).all())

    def test_renamed_company_keeps_one_identity(self):
        frame = pd.DataFrame({
            "date": pd.to_datetime(["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-03"]),
            "symbol": ["OLD", "NEW", "NEW", "OTHER"], "isin": ["INE1", "INE1", "INE2", "INE9"]})
        self.assertEqual(company_ids(frame).tolist(), ["NEW", "NEW", "NEW", "OTHER"])


if __name__ == "__main__":
    unittest.main()

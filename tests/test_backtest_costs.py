"""The old backtester must charge entry and exit, and count every trade in the final balance."""

import contextlib
import io
import unittest
from pathlib import Path
from unittest.mock import patch

from src.backtest import engine as backtest
from src.backtest.engine import BacktestEngine, BacktestTrade
from tests.test_phase0_safety import make_bars

CONFIG = str(Path(__file__).resolve().parents[1] / "config.yaml")


def trade(side: str) -> BacktestTrade:
    return BacktestTrade(
        symbol="TEST", entry_date=None, exit_date=None, signal=side, strength="STRONG", regime="BULL",
        entry_price=100.0, exit_price=None, position_size_pct=2.0, alpha_score=0.7, cost_pct=0.15,
    )


class BacktestCostTests(unittest.TestCase):
    def close(self, side: str, price: float, asset_class: str) -> tuple[float, BacktestTrade]:
        item = trade(side)
        return BacktestEngine._close(item, price, None, 100_000.0, asset_class), item

    def test_both_sides_are_charged(self) -> None:
        # 2,000 invested, up 5%, less 0.15% twice
        change, item = self.close("BUY", 105.0, "us_stock")
        self.assertAlmostEqual(item.net_pnl_pct, 4.7)
        self.assertAlmostEqual(change, 94.0)
        self.assertAlmostEqual(self.close("SELL", 95.0, "us_stock")[1].net_pnl_pct, 4.7)

    def test_gain_smaller_than_the_round_trip_is_a_loss(self) -> None:
        self.assertEqual(self.close("BUY", 100.2, "us_stock")[1].outcome, "LOSS")

    def test_indian_sale_pays_the_flat_demat_fee(self) -> None:
        self.assertAlmostEqual(self.close("BUY", 105.0, "indian_stock")[0], 94.0 - 15.34)
        self.assertAlmostEqual(self.close("SELL", 95.0, "indian_stock")[0], 94.0)

    def test_full_run_balance_equals_the_sum_of_its_trades(self) -> None:
        signal = {"signal": "BUY", "strength": "STRONG", "confidence": 80.0, "alpha_score": 0.7}
        with patch.object(backtest, "MarketDataConnector"):
            engine = BacktestEngine(CONFIG)
        engine.connector.get_daily.return_value = make_bars(400)
        with patch.object(engine, "alpha_model") as alpha, patch.object(engine, "regime_detector") as regime:
            alpha.score.return_value = signal
            regime.predict.return_value = ("BULL", {})
            regime.allows_signal.return_value = True
            with contextlib.redirect_stdout(io.StringIO()):
                result = engine.run("TEST")
        self.assertGreater(len(result.trades), 1)
        expected = engine.initial_capital
        for item in result.trades:
            self.assertAlmostEqual(item.net_pnl_pct, item.gross_pnl_pct - 2 * item.cost_pct, places=3)
            expected *= 1 + item.position_size_pct / 100 * item.net_pnl_pct / 100
        self.assertAlmostEqual(result.equity_curve.iloc[-1], expected, delta=0.1)


if __name__ == "__main__":
    unittest.main()

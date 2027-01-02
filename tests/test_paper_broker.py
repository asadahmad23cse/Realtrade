"""Paper fills: whole shares, fixed slippage, real charges, and the same state after a restart."""

import unittest
from datetime import date
from unittest.mock import patch

from src.execution import broker
from src.execution.broker import PaperTrader
from tests import test_phase0_safety as phase0
from tests.test_phase0_safety import make_signal


class PaperBrokerTests(unittest.TestCase):
    def setUp(self) -> None:
        clock = patch.object(broker, "today_ist", return_value=date(2027, 1, 4))
        clock.start()
        self.addCleanup(clock.stop)

    def test_same_signal_gives_the_same_fill(self) -> None:
        receipts = [PaperTrader().execute(make_signal(signal_id="same")) for _ in range(2)]
        self.assertEqual(receipts[0].fill_price, receipts[1].fill_price)
        self.assertEqual(receipts[0].charges, receipts[1].charges)
        self.assertEqual(receipts[0].quantity, 49)  # 5,000 buys 49 shares at 100.03, not 49.98

    def test_slot_too_small_for_one_share_is_rejected(self) -> None:
        trader = PaperTrader({"initial_capital": 30_000})
        receipt = trader.execute(make_signal(entry_price=1_400.0, position_size_pct=100 / 30))
        self.assertEqual(receipt.status, "REJECTED")
        self.assertEqual(trader.capital, 30_000)
        self.assertEqual(trader.get_open_positions(), [])

    def test_round_trip_matches_a_hand_calculation(self) -> None:
        trader = PaperTrader()
        signal = make_signal(position_size_pct=50.0, slippage_cost_pct=0.0015)
        # Buy 499 at 100.15 = 49,974.85 and pay 59.3404; sell at 109.835 = 54,807.665 and pay 72.1978.
        self.assertEqual(trader.execute(signal).quantity, 499)
        self.assertAlmostEqual(trader.capital, 100_000 - 49_974.85 - 59.34, places=2)
        receipt = trader.close_position(signal.signal_id, 110.0)
        self.assertAlmostEqual(receipt.charges["total"], 72.20, places=2)
        self.assertAlmostEqual(trader.capital, 104_701.28, places=2)
        self.assertAlmostEqual(trader.get_trade_log()[0]["pnl_amount"], 4_701.28, places=2)

    def test_cash_never_goes_negative(self) -> None:
        trader = PaperTrader()
        for _ in range(4):
            trader.execute(make_signal(position_size_pct=60.0))
            self.assertGreaterEqual(trader.capital, 0)
        self.assertEqual(len(trader.get_open_positions()), 2)
        all_in = PaperTrader()
        self.assertEqual(all_in.execute(make_signal(position_size_pct=100.0)).status, "FILLED")
        self.assertGreaterEqual(all_in.capital, 0)

    def test_demat_fee_is_paid_once_per_stock_per_day(self) -> None:
        trader = PaperTrader()
        signals = [make_signal(), make_signal(), make_signal(asset="OTHER")]
        for signal in signals:
            trader.execute(signal)
        fees = [trader.close_position(s.signal_id, 101.0).charges["demat_fee"] for s in signals]
        self.assertEqual(fees, [15.34, 0, 15.34])


class RunnerPaperTests(unittest.TestCase):
    setUp = phase0.RunnerTests.setUp
    start_runner = phase0.RunnerTests.start_runner

    def test_restart_keeps_shares_and_tracker_uses_the_real_size(self) -> None:
        first = self.start_runner()
        signal = make_signal(entry_price=1_400.0, stop_loss=1_300.0, take_profit=1_600.0)
        self.assertTrue(first._execute_and_track(signal))
        held = first.executor.get_open_positions()[0]
        self.assertEqual(held["quantity"], 3)
        # The fixed demat fee makes this small trade cost more than the model's estimate of 0.1%.
        self.assertGreater(first.portfolio.open_positions[signal.signal_id].cost_pct, 0.3)

        second = self.start_runner()
        again = second.executor.get_open_positions()[0]
        self.assertEqual(again["quantity"], 3)
        self.assertAlmostEqual(second.executor.capital, first.executor.capital, places=2)
        self.assertAlmostEqual(
            second.portfolio.open_positions[signal.signal_id].position_size_pct, 4.20126, places=3
        )

    def open_everywhere(self, runner) -> list[int]:
        return [len(runner.executor.get_open_positions()), len(runner.portfolio.open_positions),
                len(runner.store.get_open_signals())]

    def problems(self, runner) -> list:
        return runner.reconciler.reconcile_trades(
            runner.portfolio.get_open_positions_list(), runner.executor.get_open_positions(), runner.store.get_open_signals())

    def test_rejected_exit_stays_open_everywhere_then_closes_once(self) -> None:
        runner = self.start_runner()
        runner._execute_and_track(make_signal())
        refusals = (
            {"return_value": broker.OrderReceipt(status="REJECTED", error="refused")},
            {"return_value": broker.OrderReceipt(status="PENDING")},
            {"side_effect": ConnectionError("down")},
        )
        for refusal in refusals:
            with patch.object(runner.executor, "close_position", **refusal):
                runner._apply_price_updates({"TEST": 111.0})
            self.assertEqual(self.open_everywhere(runner), [1, 1, 1])
            self.assertEqual(runner.portfolio.equity, 100_000)
            self.assertEqual(self.problems(runner), [])
        runner._apply_price_updates({"TEST": 111.0})
        self.assertEqual(self.open_everywhere(runner), [0, 0, 0])
        self.assertEqual(runner.portfolio.equity, runner.executor.capital)
        self.assertEqual(len(runner.executor.get_trade_log()), 1)

    def test_rejected_exit_survives_a_restart(self) -> None:
        first = self.start_runner()
        first._execute_and_track(make_signal())
        refused = broker.OrderReceipt(status="REJECTED")
        with patch.object(first.executor, "close_position", return_value=refused):
            first._apply_price_updates({"TEST": 94.0})
        second = self.start_runner()
        self.assertEqual(self.open_everywhere(second), [1, 1, 1])
        self.assertEqual(self.problems(second), [])

    def test_failed_save_is_repeated_without_a_second_exit(self) -> None:
        runner = self.start_runner()
        runner._execute_and_track(make_signal())
        with patch.object(runner.store, "close_signal", side_effect=OSError("disk full")):
            runner._apply_price_updates({"TEST": 111.0})
        self.assertEqual(self.open_everywhere(runner), [0, 1, 1])
        self.assertEqual(self.problems(runner)[0].details["missing"], ["broker"])
        runner._apply_price_updates({})
        self.assertEqual(self.open_everywhere(runner), [0, 0, 0])
        self.assertEqual(len(runner.executor.get_trade_log()), 1)
        self.assertEqual(runner.portfolio.equity, runner.executor.capital)

    def test_money_matches_across_trades_and_restart(self) -> None:
        runner = self.start_runner()
        for name, price in (("A", 111.0), ("B", 94.0), ("C", 110.5)):
            runner._execute_and_track(make_signal(asset=name))
            runner._execute_and_track(make_signal(asset="HELD"))
            runner._apply_price_updates({name: price})
        self.assertEqual(self.open_everywhere(runner), [3, 3, 3])  # three trades in one stock stay separate
        self.assertEqual(self.problems(runner), [])
        self.assertAlmostEqual(runner.executor.get_equity(), runner.portfolio.equity, places=6)
        saved = sum(row["pnl_amount"] for row in runner.store.get_closed_signals())
        self.assertAlmostEqual(100_000 + saved, runner.portfolio.equity, places=6)
        again = self.start_runner()
        self.assertAlmostEqual(again.portfolio.equity, runner.portfolio.equity, places=6)
        self.assertAlmostEqual(again.executor.capital, runner.executor.capital, places=2)
        self.assertEqual(self.problems(again), [])

    def test_simulated_fills_never_change_the_cost_estimate(self) -> None:
        runner = self.start_runner()
        runner.cfg["execution"]["eta_calibration_min_samples"] = 2
        runner.impact_calibrator.min_samples = 2
        before = runner.signal_engine._cost_model.eta
        for name in ("A", "B", "C"):
            self.assertTrue(runner._execute_and_track(make_signal(asset=name)))
        self.assertEqual(runner.signal_engine._cost_model.eta, before)

        real = broker.OrderReceipt(status="FILLED", broker="zerodha", fill_price=100.5)
        with patch.object(runner.executor, "execute", return_value=real):
            for name in ("D", "E"):
                runner._execute_and_track(make_signal(asset=name))
        self.assertNotEqual(runner.signal_engine._cost_model.eta, before)

    def test_unaffordable_order_is_not_tracked(self) -> None:
        runner = self.start_runner()
        self.assertFalse(runner._execute_and_track(make_signal(entry_price=9_000.0)))
        self.assertEqual(runner.portfolio.open_positions, {})
        self.assertEqual(runner.store.get_open_signals(), [])


if __name__ == "__main__":
    unittest.main()

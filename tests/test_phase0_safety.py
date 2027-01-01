"""Regression tests for the Phase 0 bugs. None of these touch the network."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd
import yaml

from src.alpha.factor_model import AlphaFactorModel, _bootstrap_ic_ci
from src.execution import broker as broker_module
from src.execution.broker import BreezeExecutor, PaperTrader, ZerodhaExecutor, create_executor
from src.features.engineer import FeatureEngineer
from src.research.lookahead import LookaheadBiasAuditor
from src.risk.portfolio import PortfolioTracker
from src.scheduler import live_runner
from src.scheduler.live_runner import LiveRunner
from src.signals.engine import SignalEngine, TradingSignal
from src.utils.math_utils import bootstrap_confidence_interval

ROOT = Path(__file__).resolve().parents[1]


def make_bars(periods: int, freq: str = "D", seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, periods)))
    open_ = close * (1 + rng.normal(0, 0.003, periods))
    return pd.DataFrame(
        {
            "Open": open_,
            "High": np.maximum(open_, close) * 1.004,
            "Low": np.minimum(open_, close) * 0.996,
            "Close": close,
            "Volume": rng.integers(500_000, 2_000_000, periods).astype(float),
        },
        index=pd.date_range("2024-01-01", periods=periods, freq=freq),
    )


def make_signal(**overrides) -> TradingSignal:
    values = dict(
        asset="TEST", asset_class="indian_stock", timeframe="swing", signal="BUY",
        strength="STRONG", entry_price=100.0, stop_loss=95.0, take_profit=110.0,
        position_size_pct=5.0, slippage_cost_pct=0.0003, cost_pct=0.1,
    )
    return TradingSignal(**{**values, **overrides})


def generate(engine: SignalEngine, side: str, alpha: float, **overrides):
    values = dict(
        asset="TEST", asset_class="indian_stock", timeframe="swing",
        alpha_result={"signal": side, "strength": "STRONG", "confidence": 80.0, "alpha_score": alpha},
        regime="BULL", regime_allows=True, hurst=0.5, entry_price=100.0, atr_14=1.0,
        kelly_fraction=5.0, position_size_pct=2.0,
    )
    return engine.generate(**{**values, **overrides})


class LiveBrokerBlockTests(unittest.TestCase):
    CREDS = {"api_key": "x", "api_secret": "x", "session_token": "x"}

    def test_factory_refuses_live_and_unknown_brokers(self) -> None:
        for name in ("zerodha", "breeze"):
            with self.assertRaises(broker_module.LiveTradingDisabledError):
                create_executor({"execution": {"broker": name}})
        with self.assertRaises(ValueError):
            create_executor({"execution": {"broker": "papr"}})
        self.assertIsInstance(create_executor({}), PaperTrader)

    def test_breeze_never_reports_a_fill(self) -> None:
        breeze = BreezeExecutor(self.CREDS)
        self.assertEqual(breeze.execute(make_signal()).status, "REJECTED")
        self.assertEqual(breeze.close_position("x", 1.0).status, "REJECTED")

    def test_connected_zerodha_cannot_place_an_order(self) -> None:
        calls = []
        zerodha = ZerodhaExecutor()
        zerodha._kite = SimpleNamespace(
            place_order=lambda **kw: calls.append(kw) or "1",
            TRANSACTION_TYPE_BUY="BUY", TRANSACTION_TYPE_SELL="SELL", VARIETY_BO="bo",
            PRODUCT_MIS="MIS", ORDER_TYPE_LIMIT="LIMIT",
        )
        self.assertEqual(zerodha.execute(make_signal()).status, "REJECTED")
        self.assertEqual(calls, [])


class CostTests(unittest.TestCase):
    def test_signal_carries_a_cost(self) -> None:
        self.assertGreater(generate(SignalEngine(), "BUY", 0.7).cost_pct, 0)

    def test_costly_signal_is_rejected(self) -> None:
        expensive = SignalEngine({"slippage": {"indian_stock": 0.9}})
        self.assertIsNone(generate(expensive, "BUY", 0.7))
        self.assertIsNone(generate(expensive, "SELL", -0.7))

    def test_sell_signals_pass_the_filter(self) -> None:
        sell = generate(SignalEngine(), "SELL", -0.7)
        self.assertIsNotNone(sell)
        self.assertTrue(-0.7 < sell.net_alpha_score < 0)

    def test_closed_trade_pays_round_trip_cost(self) -> None:
        tracker = PortfolioTracker()
        tracker.open_position(make_signal())
        event = tracker.update_prices({"TEST": 110.0})[0]
        self.assertAlmostEqual(event["pnl_pct"], 10.0 - 2 * 0.1)


class FutureLeakTests(unittest.TestCase):
    def setUp(self) -> None:
        self.raw = make_bars(400)
        self.compute = lambda raw: FeatureEngineer().compute_all_features(raw, timeframe="daily")

    def test_past_features_ignore_future_bars(self) -> None:
        # A future volume and price shock must not rewrite history.
        shocked = self.raw.copy()
        shocked.iloc[-30:] *= [3, 3, 3, 3, 50]
        cut = self.raw.index[-31]
        past, after = self.compute(self.raw).loc[:cut], self.compute(shocked).loc[:cut]
        pd.testing.assert_frame_equal(past, after)

    def test_vpin_still_varies(self) -> None:
        self.assertGreater(self.compute(self.raw)["VPIN"].nunique(), 5)

    def test_auditor_passes_clean_features_and_catches_a_planted_leak(self) -> None:
        auditor = LookaheadBiasAuditor()
        clean = auditor.audit(self.raw, self.compute(self.raw), compute_features=self.compute)
        self.assertEqual(clean.issues, [])

        def leaky(raw: pd.DataFrame) -> pd.DataFrame:
            return self.compute(raw).assign(Leak=lambda d: d["Close"] / d["Close"].mean())

        result = auditor.audit(self.raw, leaky(self.raw), compute_features=leaky)
        self.assertFalse(result.passed)
        self.assertEqual([i.split(":")[0] for i in result.issues], ["Leak"])


class IntradayTests(unittest.TestCase):
    def test_configured_lookback_is_long_enough_to_score(self) -> None:
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        sessions = int(cfg["data"]["intraday_lookback"].rstrip("d"))
        # One session fewer: today's has only just started at the open.
        bars = make_bars(75 * (sessions - 1), freq="5min")
        features = FeatureEngineer().compute_all_features(bars, timeframe="intraday")
        self.assertNotIn("reason", AlphaFactorModel().score(features))

    def test_old_bars_are_not_fresh(self) -> None:
        now = pd.Timestamp.now(tz="UTC")
        self.assertTrue(live_runner._is_fresh(now - pd.Timedelta(minutes=5), 30))
        self.assertTrue(live_runner._is_fresh(now.tz_convert("Asia/Kolkata"), 30))
        self.assertFalse(live_runner._is_fresh(now - pd.Timedelta(days=1), 30))


class ScoreTests(unittest.TestCase):
    def test_a_genuinely_predictive_factor_produces_a_signal(self) -> None:
        # Volume flow on each day decides the next day's return.
        bars = make_bars(300)
        flow = np.sin(np.arange(300) * 0.9)
        returns = np.roll(flow, 1) * 0.01
        bars["Returns"] = returns
        bars["Close"] = 100 * np.cumprod(1 + returns)
        bars["SMA_20"], bars["BB_Std"] = bars["Close"], 1.0
        bars["OBV_Slope"] = bars["CMF"] = bars["Volume_Osc"] = flow
        result = AlphaFactorModel(alpha_threshold=0.15).score(bars)
        self.assertGreater(result["ic_weights"]["F3"], 0.5)
        self.assertNotEqual(result["alpha_score"], 0.0)


class BootstrapTests(unittest.TestCase):
    def test_fast_version_matches_the_original_statistic(self) -> None:
        rng = np.random.default_rng(1)
        f, r = pd.Series(rng.normal(size=126)), pd.Series(rng.normal(size=126))
        slow = bootstrap_confidence_interval(
            np.arange(126), statistic=lambda i: np.corrcoef(f[i], r[i])[0, 1]
        )
        np.testing.assert_allclose(_bootstrap_ic_ci(f, r), slow, atol=1e-10)


class RunnerTests(unittest.TestCase):
    """Drives the real LiveRunner against a temporary database."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        cfg["database"]["url"] = str(Path(tmp.name) / "signals.db")
        self.config = Path(tmp.name) / "config.yaml"
        self.config.write_text(yaml.safe_dump(cfg), encoding="utf-8")
        alerts = patch.object(live_runner, "fire_all_alerts")
        alerts.start()
        self.addCleanup(alerts.stop)

    def start_runner(self) -> LiveRunner:
        runner = LiveRunner(config_path=str(self.config))
        self.addCleanup(runner.store.engine.dispose)
        return runner

    def test_close_reaches_tracker_broker_and_database(self) -> None:
        runner = self.start_runner()
        self.assertTrue(runner._execute_and_track(make_signal()))
        runner._apply_price_updates({"TEST": 111.0})
        self.assertEqual(runner.portfolio.open_positions, {})
        self.assertEqual(runner.executor.get_open_positions(), [])
        self.assertEqual(runner.store.get_open_signals(), [])
        self.assertGreater(runner.executor.capital, 100_000)

    def test_restart_keeps_positions_equity_and_daily_loss(self) -> None:
        first = self.start_runner()
        first._execute_and_track(make_signal(asset="DONE"))
        first._apply_price_updates({"DONE": 94.0})
        open_signal = make_signal(asset="HELD")
        first._execute_and_track(open_signal)
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        snapshot = first.portfolio.get_snapshot_dict()
        first.store.save_snapshot(
            {**snapshot, "timestamp": yesterday.replace(tzinfo=None).isoformat(), "total_pnl_pct": 2.0}
        )

        second = self.start_runner()
        self.assertEqual(list(second.portfolio.open_positions), [open_signal.signal_id])
        self.assertAlmostEqual(second.portfolio.equity, first.portfolio.equity, places=4)
        self.assertEqual(len(second.executor.get_open_positions()), 1)
        self.assertAlmostEqual(second.executor.get_equity(), second.portfolio.equity, places=4)
        # Yesterday ended +2%, today is down: the loss must survive the restart.
        self.assertLess(second.portfolio.daily_pnl_pct, -2.0)

        second._apply_price_updates({"HELD": 111.0})
        self.assertEqual(second.executor.get_open_positions(), [])
        self.assertEqual(second.store.get_open_signals(), [])

    def test_unfilled_statuses_never_become_positions(self) -> None:
        runner = self.start_runner()
        receipt = broker_module.OrderReceipt(status="DRY_RUN")
        with patch.object(runner.executor, "execute", return_value=receipt):
            self.assertFalse(runner._execute_and_track(make_signal()))
        self.assertEqual(runner.store.get_open_signals(), [])
        self.assertEqual(runner.store.get_recent_orders()[0]["state"], "REJECTED")


if __name__ == "__main__":
    unittest.main()

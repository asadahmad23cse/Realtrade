"""
Gap 3 Fix — Broker Execution Engine.

Abstract interface + concrete implementations for:
    1. Paper Trader (simulated fills with slippage)
    2. Zerodha Kite Connect (bracket orders)
    3. ICICI Breeze (stub, future extension)

Signal flow:
    SignalEngine.generate() → TradingSignal → ExecutionEngine.execute()

Bracket Order Logic (Zerodha):
    BUY signal:
        - Place BUY bracket order at entry_price
        - Stoploss trigger = signal.stop_loss
        - Target = signal.take_profit
        - Trailing SL if ATR > 2% of entry

Paper Trading:
    - Fills whole shares at a fixed slippage, never spending more cash than it has
    - Deducts Indian statutory charges on entry and exit
    - Tracks positions in memory
    - Computes PnL on close

Usage:
    engine = PaperTrader(config)
    receipt = engine.execute(signal)
    engine.get_open_positions()
    engine.close_position(signal_id, current_price)
"""

import logging
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

from src.risk.india_charges import Charges, delivery_charges, today_ist

logger = logging.getLogger(__name__)

# Real-money execution is deliberately blocked in code, not in config, so a
# config edit alone can never send an order. Lifted only in the live phase.
LIVE_TRADING_ENABLED = False


class LiveTradingDisabledError(RuntimeError):
    """Raised when a live broker is requested while live trading is blocked."""


def _live_blocked_receipt(signal, broker: str) -> "OrderReceipt":
    return OrderReceipt(
        signal_id=signal.signal_id,
        asset=signal.asset,
        side=signal.signal,
        status="REJECTED",
        broker=broker,
        error="Live trading is disabled",
    )


@dataclass
class OrderReceipt:
    """Result of an order execution attempt."""
    order_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    signal_id: str = ""
    asset: str = ""
    side: str = ""           # BUY | SELL
    order_type: str = ""     # BRACKET | MARKET | LIMIT
    status: str = "PENDING"  # PENDING | FILLED | REJECTED | CANCELLED
    fill_price: float = 0.0
    fill_time: datetime = field(default_factory=datetime.utcnow)
    slippage_pct: float = 0.0
    broker: str = ""
    error: str = ""
    quantity: float = 0.0
    position_size_pct: float = 0.0   # share of equity actually invested
    cost_pct: float = 0.0            # expected one-way cost at this size, percent
    charges: dict = field(default_factory=dict)  # rupees, by item
    pnl_pct: float | None = None     # on closing, after charges and slippage
    pnl_amount: float | None = None  # the same in rupees

    def to_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "signal_id": self.signal_id,
            "asset": self.asset,
            "side": self.side,
            "order_type": self.order_type,
            "status": self.status,
            "fill_price": self.fill_price,
            "fill_time": self.fill_time.isoformat(),
            "slippage_pct": self.slippage_pct,
            "broker": self.broker,
            "error": self.error,
            "quantity": self.quantity,
            "position_size_pct": self.position_size_pct,
            "cost_pct": self.cost_pct,
            "charges": self.charges,
            "pnl_pct": self.pnl_pct,
            "pnl_amount": self.pnl_amount,
        }


class BrokerBase(ABC):
    """Abstract broker interface for signal execution."""

    @abstractmethod
    def execute(self, signal) -> OrderReceipt:
        """Execute a TradingSignal, return an OrderReceipt."""
        ...

    @abstractmethod
    def cancel(self, order_id: str) -> bool:
        """Cancel a pending order."""
        ...

    @abstractmethod
    def get_open_positions(self) -> list[dict]:
        """Return all open positions."""
        ...

    @abstractmethod
    def close_position(self, signal_id: str, current_price: float) -> OrderReceipt:
        """Close a position by signal_id."""
        ...


# ------------------------------------------------------------------
# Paper Trader (simulated execution)
# ------------------------------------------------------------------

class PaperTrader(BrokerBase):
    """
    Simulated broker for paper trading.

    Fills whole shares instantly at the signal's fixed slippage and deducts real
    charges, so the same signal always gives the same fill. Tracks positions in memory.
    """

    def __init__(self, config: dict | None = None):
        cfg = config or {}
        self.initial_capital = cfg.get("initial_capital", 100_000)
        self.capital = self.initial_capital
        self._positions: dict[str, dict] = {}  # signal_id → position dict
        self._closed: list[dict] = []
        self._demat_fee_paid: set[tuple] = set()  # (asset, day) already charged

    @staticmethod
    def _charges(asset_class: str, side: str, value: float, demat_fee: bool = False) -> Charges:
        if asset_class != "indian_stock":
            return Charges(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        return delivery_charges(side, value, today_ist(), demat_fee)

    def execute(self, signal) -> OrderReceipt:
        """Buy or sell as many whole shares as the position size and the cash allow."""
        slippage = signal.slippage_cost_pct
        direction = 1 if signal.signal == "BUY" else -1
        fill_price = signal.entry_price * (1 + direction * slippage)
        equity = self.get_equity()

        quantity, charges = 0, None
        if fill_price > 0:
            quantity = int(max(equity * signal.position_size_pct / 100.0, 0.0) // fill_price)
        while quantity > 0:
            charges = self._charges(signal.asset_class, signal.signal, quantity * fill_price)
            shortfall = quantity * fill_price + charges.total - self.capital
            if shortfall <= 0:
                break
            quantity -= max(int(shortfall // fill_price), 1)
        if quantity < 1 or charges is None:
            return OrderReceipt(
                signal_id=signal.signal_id, asset=signal.asset, side=signal.signal,
                status="REJECTED", broker="paper",
                error=f"Not enough money for one share at {fill_price:.2f}",
            )

        value = quantity * fill_price
        position = {
            "signal_id": signal.signal_id,
            "asset": signal.asset,
            "asset_class": signal.asset_class,
            "side": signal.signal,
            "entry_price": signal.entry_price,
            "fill_price": fill_price,
            "stop_loss": signal.stop_loss,
            "take_profit": signal.take_profit,
            "position_size_pct": round(value / equity * 100, 4),
            "open_time": datetime.utcnow(),
            "quantity": quantity,
            "slippage": slippage,
            "entry_charges": charges.to_dict(),
            # Cash tied up, entry charges included: profit is recognised on closing.
            "capital_allocated": value + charges.total,
        }
        self._positions[signal.signal_id] = position
        self.capital -= position["capital_allocated"]

        exit_side = "SELL" if signal.signal == "BUY" else "BUY"
        exit_charges = self._charges(signal.asset_class, exit_side, value, demat_fee=exit_side == "SELL")
        receipt = OrderReceipt(
            signal_id=signal.signal_id,
            asset=signal.asset,
            side=signal.signal,
            order_type="BRACKET",
            status="FILLED",
            fill_price=round(fill_price, 6),
            slippage_pct=round(slippage * 100, 5),
            broker="paper",
            quantity=quantity,
            position_size_pct=position["position_size_pct"],
            cost_pct=round(slippage * 100 + (charges.total + exit_charges.total) / 2 / value * 100, 4),
            charges=charges.to_dict(),
        )
        logger.info(
            "PAPER FILL: %s %d %s @ %.4f (charges=%.2f) | capital remaining: %.0f",
            signal.signal, quantity, signal.asset, fill_price, charges.total, self.capital,
        )
        return receipt

    def cancel(self, order_id: str) -> bool:
        return False  # Paper orders fill instantly

    def get_open_positions(self) -> list[dict]:
        return list(self._positions.values())

    def close_position(self, signal_id: str, current_price: float) -> OrderReceipt:
        pos = self._positions.pop(signal_id, None)
        if pos is None:
            return OrderReceipt(status="REJECTED", error="No open position found")

        side = "SELL" if pos["side"] == "BUY" else "BUY"
        direction = 1 if pos["side"] == "BUY" else -1
        close_price = current_price * (1 - direction * pos["slippage"])
        # The demat fee is charged once per stock per day, and only when shares are sold.
        fee_key = (pos["asset"], today_ist())
        demat_fee = side == "SELL" and fee_key not in self._demat_fee_paid
        charges = self._charges(pos["asset_class"], side, pos["quantity"] * close_price, demat_fee)
        if demat_fee:
            self._demat_fee_paid.add(fee_key)

        gross = direction * (close_price - pos["fill_price"]) * pos["quantity"]
        pnl_amount = gross - pos["entry_charges"]["total"] - charges.total
        pnl_pct = pnl_amount / (pos["fill_price"] * pos["quantity"]) * 100
        self.capital += pos["capital_allocated"] + pnl_amount

        closed = {
            **pos,
            "close_price": close_price,
            "close_time": datetime.utcnow(),
            "exit_charges": charges.to_dict(),
            "pnl_pct": round(pnl_pct, 4),       # after charges and slippage
            "pnl_amount": round(pnl_amount, 2),
        }
        self._closed.append(closed)

        logger.info(
            "PAPER CLOSE: %s %d %s @ %.4f → %.4f  net PnL=%.2f%% (%.2f)",
            pos["side"], pos["quantity"], pos["asset"], pos["fill_price"], close_price, pnl_pct, pnl_amount,
        )
        return OrderReceipt(
            signal_id=signal_id,
            asset=pos["asset"],
            side="CLOSE",
            order_type="MARKET",
            status="FILLED",
            fill_price=close_price,
            slippage_pct=round(pos["slippage"] * 100, 5),
            broker="paper",
            quantity=pos["quantity"],
            charges=charges.to_dict(),
            pnl_pct=round(pnl_pct, 4),
            pnl_amount=pnl_amount,
        )

    def restore(self, open_signals: list[dict], equity: float) -> None:
        """Rebuild positions from stored signals and their filled quantity after a restart."""
        self._positions = {}
        for row in open_signals:
            fill_price = row.get("execution_price") or row["entry_price"]
            quantity = int(row["quantity"])
            value = quantity * fill_price
            charges = self._charges(row["asset_class"], row["signal"], value)
            self._positions[row["signal_id"]] = {
                "signal_id": row["signal_id"],
                "asset": row["asset"],
                "asset_class": row["asset_class"],
                "side": row["signal"],
                "entry_price": row["entry_price"],
                "fill_price": fill_price,
                "stop_loss": row["stop_loss"],
                "take_profit": row["take_profit"],
                "position_size_pct": row["position_size_pct"],
                "open_time": datetime.fromisoformat(row["timestamp"]),
                "quantity": quantity,
                "slippage": row["slippage_cost_pct"],
                "entry_charges": charges.to_dict(),
                "capital_allocated": value + charges.total,
            }
        self.capital = equity - sum(
            p["capital_allocated"] for p in self._positions.values()
        )

    def get_equity(self) -> float:
        """Cash plus open positions at cost, entry charges included."""
        return self.capital + sum(p["capital_allocated"] for p in self._positions.values())

    def get_trade_log(self) -> list[dict]:
        return self._closed


# ------------------------------------------------------------------
# Zerodha Kite Connect (real broker execution)
# ------------------------------------------------------------------

class ZerodhaExecutor(BrokerBase):
    """
    Zerodha Kite Connect bracket order execution.

    Requires:
        pip install kiteconnect
        ZERODHA_API_KEY and ZERODHA_ACCESS_TOKEN in .env

    Bracket Order:
        - Entry: LIMIT at signal.entry_price
        - Stoploss: signal.stop_loss
        - Target: signal.take_profit
        - Trailing stoploss: if ATR > 2% of entry → trail by 1 ATR
    """

    def __init__(self, config: dict | None = None):
        cfg = config or {}
        self._api_key = cfg.get("api_key", "")
        self._access_token = cfg.get("access_token", "")
        self._kite = None
        self._connect()

    def _connect(self) -> None:
        if not self._api_key or not self._access_token:
            logger.warning("Zerodha: no API key/token — running in DRY RUN mode")
            return
        try:
            from kiteconnect import KiteConnect
            self._kite = KiteConnect(api_key=self._api_key)
            self._kite.set_access_token(self._access_token)
            logger.info("Zerodha Kite connected successfully")
        except ImportError:
            logger.warning("kiteconnect not installed — pip install kiteconnect")
        except Exception as exc:
            logger.error("Zerodha connection failed: %s", exc)

    def execute(self, signal) -> OrderReceipt:
        if not LIVE_TRADING_ENABLED:
            return _live_blocked_receipt(signal, "zerodha")
        if self._kite is None:
            logger.warning("Zerodha: DRY RUN — not executing %s %s", signal.signal, signal.asset)
            return OrderReceipt(
                signal_id=signal.signal_id,
                asset=signal.asset,
                side=signal.signal,
                status="DRY_RUN",
                broker="zerodha",
                error="No API connection",
            )

        try:
            # Map signal to Kite params
            tradingsym = signal.asset  # NSE symbol
            exchange = "NSE" if signal.asset_class == "indian_stock" else "NFO"
            transaction = (
                self._kite.TRANSACTION_TYPE_BUY
                if signal.signal == "BUY"
                else self._kite.TRANSACTION_TYPE_SELL
            )

            # Calculate quantity from position size
            # (simplified — real implementation needs lot size for F&O)
            price = signal.entry_price
            sl_points = abs(price - signal.stop_loss)
            tp_points = abs(signal.take_profit - price)

            # Bracket order
            order_id = self._kite.place_order(
                variety=self._kite.VARIETY_BO,
                exchange=exchange,
                tradingsymbol=tradingsym,
                transaction_type=transaction,
                quantity=1,  # TODO: calculate proper lot size
                price=round(price, 2),
                stoploss=round(sl_points, 2),
                squareoff=round(tp_points, 2),
                product=self._kite.PRODUCT_MIS,
                order_type=self._kite.ORDER_TYPE_LIMIT,
            )

            logger.info("Zerodha BO placed: %s %s #%s", signal.signal, signal.asset, order_id)
            return OrderReceipt(
                order_id=str(order_id),
                signal_id=signal.signal_id,
                asset=signal.asset,
                side=signal.signal,
                order_type="BRACKET",
                status="PLACED",
                fill_price=price,
                broker="zerodha",
            )
        except Exception as exc:
            logger.error("Zerodha order failed: %s", exc)
            return OrderReceipt(
                signal_id=signal.signal_id,
                asset=signal.asset,
                status="REJECTED",
                broker="zerodha",
                error=str(exc),
            )

    def cancel(self, order_id: str) -> bool:
        if self._kite is None:
            return False
        try:
            self._kite.cancel_order(self._kite.VARIETY_BO, order_id)
            return True
        except Exception as exc:
            logger.error("Cancel failed for %s: %s", order_id, exc)
            return False

    def get_open_positions(self) -> list[dict]:
        if self._kite is None:
            return []
        try:
            return self._kite.positions().get("net", [])
        except Exception:
            return []

    def close_position(self, signal_id: str, current_price: float) -> OrderReceipt:
        # Bracket orders auto-close on SL/TP hit
        return OrderReceipt(
            signal_id=signal_id,
            status="INFO",
            broker="zerodha",
            error="Bracket orders auto-close on SL/TP",
        )


class BreezeExecutor(BrokerBase):
    """
    ICICI Breeze placeholder. Rejects every order: no API integration exists.
    """

    def __init__(self, config: dict | None = None):
        cfg = config or {}
        self._api_key = cfg.get("api_key", "")
        self._api_secret = cfg.get("api_secret", "")
        self._session_token = cfg.get("session_token", "")

    def execute(self, signal) -> OrderReceipt:
        # No Breeze API call exists yet, so never report a fill.
        receipt = _live_blocked_receipt(signal, "breeze")
        receipt.error = "Breeze execution is not implemented"
        return receipt

    def cancel(self, order_id: str) -> bool:
        return False

    def get_open_positions(self) -> list[dict]:
        return []

    def close_position(self, signal_id: str, current_price: float) -> OrderReceipt:
        return OrderReceipt(
            signal_id=signal_id,
            status="REJECTED",
            broker="breeze",
            error="Breeze execution is not implemented",
        )


# ------------------------------------------------------------------
# Factory
# ------------------------------------------------------------------

def create_executor(config: dict | None = None) -> BrokerBase:
    """
    Create the appropriate executor based on config.

    config.execution.broker = 'paper' | 'zerodha' | 'breeze'
    Live brokers raise LiveTradingDisabledError while LIVE_TRADING_ENABLED is
    False; unknown names raise ValueError instead of silently using paper.
    """
    cfg = config or {}
    execution_cfg = cfg.get("execution", {})
    broker = execution_cfg.get("broker", "paper")

    if broker == "paper":
        return PaperTrader(execution_cfg)
    if broker not in {"zerodha", "breeze"}:
        raise ValueError(f"Unknown broker: {broker!r}")
    if not LIVE_TRADING_ENABLED:
        raise LiveTradingDisabledError(
            f"Broker {broker!r} is blocked: live trading is disabled. Use 'paper'."
        )
    if broker == "zerodha":
        return ZerodhaExecutor(execution_cfg)
    return BreezeExecutor(execution_cfg)

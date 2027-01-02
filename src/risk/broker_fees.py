"""
What one delivery trade costs at each broker. For comparing brokers only: recorded paper results keep their own charges.

Taxes and exchange fees are the same everywhere and come from india_charges.py. Read on 2 January 2027:
- Zerodha: no brokerage, demat fee 15.34 per sale. https://zerodha.com/charges/
- Upstox: 20 per order, demat fee 20 plus GST. https://upstox.com/brokerage-charges/
  Its 10 per API order ended on 31 December 2026, and no rate for 2027 was found. So 20 is the one to plan with.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from src.risk.india_charges import delivery_charges, rates_on


@dataclass(frozen=True)
class Broker:
    name: str
    per_order: float            # rupees, before GST
    demat_fee: float | None     # rupees with GST, per share sold on a day. None: the one in india_charges.py


BROKERS = (Broker("Zerodha", 0.0, None), Broker("Upstox, 10 an order (ended, may return)", 10.0, 23.60), Broker("Upstox, 20 an order", 20.0, 23.60))


def round_trip(broker: Broker, bought: float, sold: float, day: date, buys: int = 1, sells: int = 1) -> float:
    """All charges in rupees for a purchase and its sale, without slippage. An order split in two pays twice."""
    gst = 1 + rates_on(day).gst
    shared = delivery_charges("BUY", bought, day).total + delivery_charges("SELL", sold, day).total
    demat = rates_on(day).demat_fee if broker.demat_fee is None else broker.demat_fee
    return shared + (buys + sells) * broker.per_order * gst + demat


def fees_report(book: dict, today: date) -> str:
    """Every automatic paper trade with a position: real sale price if sold, otherwise as if sold at the planned price."""
    lines, totals, invested = [], [0.0] * len(BROKERS), 0.0
    for key, signal in book["signal"].items():
        entry, end = book["entry"].get(key), book["exit"].get(key)
        if signal["origin"] != "auto" or signal["decision"] != "accepted" or (entry and entry["price"] is None):
            continue
        price = entry["price"] if entry else signal["close"]
        bought, sold = signal["quantity"] * price, signal["quantity"] * (end["price"] if end else price)
        costs = [round_trip(b, bought, sold, today) for b in BROKERS]
        totals, invested = [t + c for t, c in zip(totals, costs)], invested + bought
        lines.append(f"{signal['symbol']:12} {bought:>9,.0f}  " + "  ".join(f"{c:7.0f} ({c / bought:.2%})" for c in costs) + ("" if end else "  not sold yet: sale at the purchase price"))
    if not lines:
        return "No paper trades yet"
    head = f"{'Share':12} {'Invested':>9}  " + " | ".join(b.name for b in BROKERS)
    return "\n".join([head, *lines, f"{'Together':12} {invested:>9,.0f}  " + "  ".join(f"{t:7.0f} ({t / invested:.2%})" for t in totals)])

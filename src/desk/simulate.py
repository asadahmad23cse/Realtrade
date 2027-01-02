"""
What would have happened to one paper trade, from daily prices. Every doubtful case is decided against the trade.

- Bought at the official open, sold at the open or at the stop or target price. Slippage is paid each way.
- If a day's range touches both stop and target, the stop counts, because daily prices don't show which came first.
- A price that opens beyond the stop is sold at that open, so a gap loses more than planned.
- On a day without any range the share was probably locked at its price limit, so nothing can be bought or sold.
"""

from __future__ import annotations

import math
from datetime import date

import numpy as np

from src.experiment.results_drift import DESIGN
from src.risk.india_charges import RATE_TABLE, delivery_charges

SLIPPAGE = DESIGN["slippage"]
FIRST_RATES = RATE_TABLE[0][0]
REASONS = {"stop": "Stop reached", "gap": "Opened below the stop", "target": "Target reached", "time": "Time limit", "person": "You closed it", "gone": "Stopped trading"}


def enter(bar, stop: float, limit: float | None) -> tuple[float | None, str]:
    """The opening price paid, or None and why the trade didn't happen. bar: open, high, low, close."""
    opened, high, low = (float(v) for v in bar[:3])
    if not all(map(math.isfinite, (opened, high, low))) or opened <= 0:
        return None, "No trading that day"
    if high == low:
        return None, "Locked at its price limit"
    if opened <= stop:
        return None, "Opened below the stop"
    if limit is not None and opened > limit:
        return None, "Opened too far above the signal"
    return opened, ""


def follow(bars: np.ndarray, entry: float, stop: float | None, target: float | None, hold: int | None, leave_at: int | None = None) -> dict:
    """
    From the entry day to the last day given. bars: one row per session with open, high, low, close, dividend.

    leave_at: the row at whose open a person asked to sell. Returns the exit, or how the trade stands now.
    """
    best = worst = entry
    paid, held, last = 0.0, 0, entry
    for k, (opened, high, low, close, dividend) in enumerate(bars):
        if not (math.isfinite(opened) and math.isfinite(high) and math.isfinite(low)):
            continue
        if k:
            paid += dividend if math.isfinite(dividend) else 0.0  # held since before the ex-date
        price = reason = None
        if high != low:
            if k and leave_at is not None and k >= leave_at:
                price, reason = opened, "person"
            elif k and hold is not None and held >= hold:
                price, reason = opened, "time"
            elif k and stop is not None and opened <= stop:
                price, reason = opened, "gap"
            elif k and target is not None and opened >= target:
                price, reason = opened, "target"
            elif stop is not None and low <= stop:
                price, reason = stop, "stop"
            elif target is not None and high >= target:
                price, reason = target, "target"
        if reason is not None:
            at_open = price == opened and reason != "stop"
            worst = min(worst, price, entry if at_open else low if reason == "target" else price)
            best = max(best, price)  # the day's high may have come after the sale
            return {"closed": True, "row": k, "price": float(price), "reason": reason, "at_open": bool(at_open), "dividends": paid, "sessions": held + (not at_open),
                    "worst": worst / entry - 1, "best": best / entry - 1}
        held += 1
        best, worst = max(best, high), min(worst, low)
        last = close if math.isfinite(close) else last
    return {"closed": False, "price": float(last), "dividends": paid, "sessions": held, "worst": worst / entry - 1, "best": best / entry - 1}


def rates_day(day: date) -> date:
    """Today's charges are also used for older replayed trades."""
    return max(day, FIRST_RATES)


def percent_result(entry: float, price: float, dividends: float, day: date) -> dict:
    """Per rupee invested, so trades of any size compare. Leaves out the flat demat fee, which depends on the size."""
    ratio, day = price / entry, rates_day(day)
    costs = delivery_charges("BUY", 1.0, day).total + delivery_charges("SELL", ratio, day).total + SLIPPAGE * (1 + ratio)
    gross = ratio + dividends / entry - 1
    return {"gross": gross, "costs": costs, "net": gross - costs}


def money_result(quantity: float, entry: float, price: float, dividends: float, day: date) -> dict:
    """Rupees for a real number of shares, with every charge."""
    bought, sold, day = quantity * entry, quantity * price, rates_day(day)
    charges = delivery_charges("BUY", bought, day).total + delivery_charges("SELL", sold, day, demat_fee=True).total
    slip, gross = SLIPPAGE * (bought + sold), sold - bought + quantity * dividends
    return {"invested": bought, "gross": gross, "charges": charges, "slippage": slip, "net": gross - charges - slip}

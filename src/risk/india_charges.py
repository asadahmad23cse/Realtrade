"""
Statutory and broker charges on Indian equity delivery trades.

Rates are for Zerodha delivery trades on NSE (https://zerodha.com/charges/), read on
2 January 2027. Brokerage is zero. When rates change, add a row; never edit an old one.
Contract notes round some items to the nearest rupee, so a real bill can differ slightly.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


@dataclass(frozen=True)
class Rates:
    stt: float          # both sides, fraction of value
    exchange: float     # both sides
    sebi: float         # both sides
    stamp: float        # purchases only
    gst: float          # on exchange and SEBI fees
    demat_fee: float    # rupees per stock sold per day, GST included


# (first day the rates are known to apply, rates), oldest first
RATE_TABLE = [
    (date(2027, 1, 1), Rates(stt=0.001, exchange=0.0000307, sebi=0.000001, stamp=0.00015, gst=0.18, demat_fee=15.34)),
]


@dataclass(frozen=True)
class Charges:
    stt: float
    exchange: float
    sebi: float
    stamp: float
    gst: float
    demat_fee: float

    @property
    def total(self) -> float:
        return sum(asdict(self).values())

    def to_dict(self) -> dict:
        return {**asdict(self), "total": self.total}


def today_ist() -> date:
    return datetime.now(IST).date()


def rates_on(day: date) -> Rates:
    for start, rates in reversed(RATE_TABLE):
        if day >= start:
            return rates
    raise ValueError(f"No Indian charge rates recorded for {day}; add them to RATE_TABLE")


def delivery_charges(side: str, value: float, day: date, demat_fee: bool = False) -> Charges:
    """
    Charges in rupees for one delivery trade.

    demat_fee: True for the first sale of a stock on a day; later sales that day don't pay it again.
    """
    if side not in {"BUY", "SELL"}:
        raise ValueError(f"Unknown side: {side}")
    rates = rates_on(day)
    exchange, sebi = value * rates.exchange, value * rates.sebi
    return Charges(
        stt=value * rates.stt,
        exchange=exchange,
        sebi=sebi,
        stamp=value * rates.stamp if side == "BUY" else 0.0,
        gst=(exchange + sebi) * rates.gst,
        demat_fee=rates.demat_fee if demat_fee else 0.0,
    )


def average_side_fraction(day: date) -> float:
    """Value-based charges per side, averaged over a purchase and a sale. Excludes the flat demat fee."""
    return (delivery_charges("BUY", 1.0, day).total + delivery_charges("SELL", 1.0, day).total) / 2

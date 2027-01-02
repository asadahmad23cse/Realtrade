"""
What a signal would have earned, and what a typical share earned over the same days.

The replay of old prices and the check of new signals both use this one file, so they can't measure differently.

- A share's return includes its dividends: in the trade, and in the average it is compared with.
- The group compared with is fixed on the signal day, so later winners can't join it.
- A demerger or unclear split makes a return meaningless. Such a trade is left out, and such a share leaves the average.
- A trade counts only once its whole time limit has passed. Otherwise quick endings would be counted first.
"""

from __future__ import annotations

from functools import cached_property

import numpy as np
import pandas as pd

from src.desk import rules, simulate
from src.desk.prices import PRICES, most_traded

LEAST_COMPARED = 0.8  # of the group must have a usable return, or there is no fair comparison
SILENT = 10           # sessions without a price before a share counts as gone
SPARE = 30            # sessions after the time limit in which a locked share may still be sold


class History:
    def __init__(self, tables: dict[str, pd.DataFrame]):
        self.tables, close = tables, tables["close"]
        self.days, self.column = close.index, {name: i for i, name in enumerate(close.columns)}
        self.raw = {n: tables[n].to_numpy(float) for n in (*PRICES, "dividend")}
        self.filled = close.ffill().to_numpy(float)
        self.paid = np.nancumsum(self.raw["dividend"], axis=0)
        self.unclear = np.nancumsum(tables["suspect"].to_numpy(float), axis=0)
        group = most_traded(tables["turnover"], rules.SIZE) & close.notna()
        if "restricted" in tables:
            group &= tables["restricted"].fillna(0.0) == 0
        self.eligible, self.group = group, group.to_numpy()

    @cached_property
    def found(self) -> dict:
        """Every signal the rules give on these prices."""
        clean = self.tables["suspect"].fillna(0.0).rolling(rules.HISTORY, min_periods=1).max() == 0
        month = pd.Series(self.days.to_period("M"), self.days)
        return rules.find(self.tables, self.eligible & clean, month != month.shift(-1))

    def unit(self, day: int, i: int) -> float:
        """Today's price of a share divided by the price printed that day. Not 1 when a split or bonus came later."""
        return float(self.tables["unit"].iat[day, i]) if "unit" in self.tables else 1.0

    def market(self, day: int, start: int, last: int, at_open: bool) -> dict:
        """The average share: bought at the first open, valued when the trade ended, with dividends whose ex-date fell in between."""
        begin, end = self.raw["open"][start], self.filled[last]
        if at_open:
            end = np.where(np.isfinite(self.raw["open"][last]), self.raw["open"][last], end)
        members = self.group[day]
        ok = members & np.isfinite(begin) & np.isfinite(end) & (self.unclear[last] == self.unclear[start])
        count = int(ok.sum())
        if not count or count < LEAST_COMPARED * members.sum():
            return {"market": None, "market_prices_only": None, "shares": count}
        begin, end, paid = begin[ok], end[ok], (self.paid[last] - self.paid[start])[ok]
        return {"market": float(((end + paid) / begin - 1).mean()), "market_prices_only": float((end / begin - 1).mean()), "shares": count}

    def play(self, i: int, day: int, stop: float, target: float | None, limit: float | None, hold: int) -> tuple[str, dict | None]:
        """One signal of this day, followed from the next open. Returns what became of it, with its result if it counts."""
        start, end = day + 1, len(self.days)
        if start + hold >= end:
            return "too recent", None
        entry, why = simulate.enter([self.raw[n][start, i] for n in PRICES], stop, limit)
        if entry is None:
            return "not bought", {"reason": why}
        until = min(start + hold + SPARE, end)
        bars = np.column_stack([self.raw[n][start:until, i] for n in (*PRICES, "dividend")])
        out = simulate.follow(bars, entry, stop, target, hold)
        if not out["closed"]:
            if until < end or np.isnan(bars[-SILENT:, 3]).all():
                out |= {"reason": "gone", "row": len(bars) - 1, "at_open": False}  # stopped trading: sold at the last price seen
            else:
                return "still open", None
        last = start + out["row"]
        if self.unclear[last, i] > self.unclear[day, i]:
            return "demerger or unclear split", None
        when = self.days[last]
        result, market = simulate.percent_result(entry, out["price"], out["dividends"], when.date()), self.market(day, start, last, out["at_open"])
        ahead = None if market["market"] is None else result["net"] - market["market"]
        return "trade", {**result, **market, "ahead": ahead, "r": result["net"] / (1 - stop / entry), "entry": entry, "price": out["price"], "dividends": out["dividends"], "sessions": out["sessions"],
                         "reason": out["reason"], "worst": out["worst"], "best": out["best"], "entry_day": self.days[start].date().isoformat(), "day": when.date().isoformat(), "month": str(self.days[start])[:7]}

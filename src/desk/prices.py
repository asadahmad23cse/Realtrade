"""
Daily prices for the signals: NSE's saved files first, then Yahoo for the days after them.

Yahoo's opens, highs and lows equal NSE's for the days both have (checked each time, a share that differs is left
out). Its closing price often comes a day late. Until then the last 5-minute price stands in, and is marked as an
estimate: on 28-31 December 2026 it was typically 0.1% to 0.4% from the official close, and over 2% for a few shares.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

from src.dashboard.terminal import clock
from src.dashboard.terminal.nse import RESTRICTED, NoData, Nse
from src.dashboard.terminal.yahoo import Yahoo
from src.experiment.nse_calendar import CALENDAR
from src.experiment.results_drift import DESIGN

PRICES = ("open", "high", "low", "close")
SHARED_DAYS, MOST_DIFFERENT = 5, 0.01
COVERAGE = 0.9  # a day counts once this share of the companies has prices


@dataclass
class Panel:
    prices: dict[str, pd.DataFrame]             # open, high, low, close, volume, turnover, dividend, suspect, unit, restricted: days by share, in today's shares
    estimated: set[pd.Timestamp] = field(default_factory=set)  # days whose closes are estimates
    nse_to: date | None = None
    problem: str | None = None
    differs: list[str] = field(default_factory=list)
    restated: list[str] = field(default_factory=list)  # left out only because Yahoo moved all its old prices by one small ratio

    @property
    def days(self) -> pd.DatetimeIndex:
        return self.prices["close"].index

    def covered(self, day: date) -> bool:
        stamp = pd.Timestamp(day)
        return stamp in self.days and self.prices["close"].loc[stamp].notna().mean() >= COVERAGE

    def bars(self, symbol: str, first: date, last: date) -> pd.DataFrame:
        """Every session between the two days, also ones on which the share didn't trade."""
        days = self.days[(self.days >= pd.Timestamp(first)) & (self.days <= pd.Timestamp(last))]
        return pd.DataFrame({name: self.prices[name][symbol].reindex(days) if symbol in self.prices[name] else np.nan for name in (*PRICES, "dividend")}, index=days)


def wide(frame: pd.DataFrame, names: dict | None = None) -> dict[str, pd.DataFrame]:
    """
    One table per figure from the prepared NSE rows. Dividends are restated in today's shares, as prices are.

    `unit` is today's price divided by the printed one. A stated dividend above 20% of the price is usually a misread
    line, so it counts only if the price really fell by about that much.
    """
    unit = frame["split"].iloc[::-1].groupby(frame["company"].iloc[::-1]).cumprod().iloc[::-1] / frame["split"]
    paid, before = frame["dividend"] * unit, frame.groupby("company")["close"].shift(1)
    real = (paid < 0.2 * before) | (((frame["open"] + paid) / before - 1).abs() < 0.15)
    frame = frame.assign(dividend=paid.where(real, 0.0), suspect=frame["suspect"].astype(float), unit=unit, restricted=frame["series"].isin(RESTRICTED).astype(float))
    good = (frame[list(PRICES)] > 0).all(axis=1)
    out = {name: frame[good].pivot(columns="company", values=name) for name in (*PRICES, "volume", "turnover", "dividend", "suspect", "unit", "restricted")}
    return {name: table.rename(columns=names) for name, table in out.items()} if names else out


def most_traded(turnover: pd.DataFrame, size: int) -> pd.DataFrame:
    """True where a share was among the most traded, judged by days up to then."""
    return turnover.fillna(0.0).rolling(DESIGN["turnover_sessions"]).median().rank(axis=1, ascending=False, method="first") <= size


@dataclass
class Official:
    """NSE's own files only, for checking a signal once they cover it."""
    history: object
    symbols: pd.DataFrame       # the company behind each symbol, by day
    actions_to: date | None     # the newest ex-date on file: later dividends and splits can't be known

    def company(self, symbol: str, day: pd.Timestamp) -> str | None:
        rows = self.symbols.loc[[day]]
        found = rows["company"][(rows["symbol"] == symbol).to_numpy()]
        return found.iloc[0] if len(found) and found.iloc[0] in self.history.column else None


class Feed:
    def __init__(self, nse: Nse, yahoo: Yahoo):
        self.nse, self.yahoo = nse, yahoo
        self._kept: tuple | None = None

    @property
    def loaded(self) -> Panel | None:
        """The newest prices that were read, without asking for any."""
        return self._kept[1] if self._kept else None

    def table(self) -> pd.DataFrame:
        return self.nse.load()["table"]

    def official_to(self) -> date:
        return self.nse.load()["date"]

    def official(self) -> Official:
        from src.desk.history import History
        loaded = self.nse.load()
        frame, actions = loaded["frame"], loaded["actions"]
        extra = [d for d in frame.index.unique() if CALENDAR.covers(d.date()) and not CALENDAR.is_session(d.date())]
        frame = frame[~frame.index.isin(extra)]  # the scan doesn't trade in special sessions either
        ever = most_traded(frame.pivot(columns="company", values="turnover"), DESIGN["universe_size"]).any()
        return Official(History(wide(frame[frame["company"].isin(ever.index[ever])])), frame[["symbol", "company"]], actions["ex_date"].max().date() if len(actions) else None)

    def load(self, through: date, extra: set[str] = frozenset(), again: bool = False) -> Panel:
        """Prices up to a finished session, for the studied shares and any others that are held."""
        loaded = self.nse.load()
        table = loaded["table"]
        listed = table[(table["turnover_rank"] <= DESIGN["universe_size"]) | table["symbol"].isin(extra)]
        key = (loaded["date"], through, tuple(sorted(listed["symbol"])))
        if self._kept and self._kept[0] == key and not again and not set(extra) & set(self._kept[1].restated):
            return self._kept[1]
        frame = loaded["frame"]
        prices = wide(frame[frame["company"].isin(listed.index)], dict(zip(listed.index, listed["symbol"])))
        panel = Panel(prices, nse_to=loaded["date"])
        if through > loaded["date"] and clock.sessions_between(loaded["date"], through):
            start = prices["close"].index[-SHARED_DAYS].date()
            try:
                self._extend(panel, self.yahoo.daily(list(prices["close"].columns), start, through), set(extra))
            except Exception as error:  # yfinance raises many kinds; the NSE days stay usable
                panel.problem = f"Yahoo didn't give the newest prices ({type(error).__name__})"
        if not panel.problem:
            self._kept = (key, panel)
        return panel

    def _extend(self, panel: Panel, newer: dict[str, pd.DataFrame], held: set[str] = frozenset()) -> None:
        """
        Add Yahoo's later days. A split after the last NSE file shows as a constant ratio on the shared days.

        A share whose prices differ is left out and gives no signal. A held one still needs a price for its stop: if all
        its old prices moved by one small ratio, as after a rights issue, the new days are real prices and are kept.
        """
        prices, last = panel.prices, pd.Timestamp(panel.nse_to)
        shared = newer["close"].index.intersection(prices["close"].index)
        ratio = newer["close"].loc[shared] / prices["close"].reindex(columns=newer["close"].columns).loc[shared]
        scale = middle = ratio.median()
        scale = scale.where((scale - 1).abs() > 0.08, 1.0)
        off = (ratio / scale - 1).abs().max()
        panel.differs = sorted(off.index[~(off <= MOST_DIFFERENT)])
        steady = (ratio / middle - 1).abs().max() <= MOST_DIFFERENT
        kept = {s for s in panel.differs if s in held and steady[s]}
        panel.restated = [s for s in panel.differs if steady[s] and s not in held]
        days = [d for d in newer["close"].index if d > last and clock.is_session(d.date())]
        for name, table in prices.items():
            old = table
            if name in (*PRICES, "dividend", "unit"):
                old = table * scale.reindex(table.columns).fillna(1.0)
            elif name == "volume":
                old = table / scale.reindex(table.columns).fillna(1.0)
            if name == "turnover":
                add = newer["close"] * newer["volume"]
            elif name == "unit":
                add = newer["close"] * 0.0 + 1.0
            else:
                add = newer[name] if name in newer else newer["close"] * 0.0
            add = add.reindex(index=days, columns=table.columns)
            add[[s for s in panel.differs if s in add and s not in kept]] = np.nan
            prices[name] = pd.concat([old, add])
        panel.estimated = {d for d in days if newer["estimated"].loc[d].any()}


def first_open(now: datetime) -> date:
    """The day of the next market open after this moment."""
    day = now.date()
    if not (clock.is_session(day) and now.time() < time(9, 15)):
        day += timedelta(days=1)
    while not clock.is_session(day):
        day += timedelta(days=1)
    return day

"""
The signal rules. Written on 2 January 2027, before any of them was run, and never tuned afterwards.

All are long only: shares can't be sold short overnight in the cash market. Each signal is decided at one close and
acted on at the next open. A changed rule needs a new `version`, which starts its record again. The ledger keeps a
fingerprint of the numbers and of this code, and refuses to scan after a silent edit.

Two rules are left out on purpose:
- The quant terminal's BUY signal, because it failed its market test.
- Buying after a jump on high volume. Its results would hint at the hidden outcome of the results experiment.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

SIZE, LOWEST_PRICE, HISTORY = 500, 20.0, 252  # most traded shares, rupees, sessions
MOMENTUM_TOP = 30


@dataclass(frozen=True)
class Strategy:
    id: str
    name: str
    idea: str
    conditions: tuple[str, ...]
    stop_atr: float             # stop below the signal's close, in average true ranges
    target_atr: float | None
    hold: int                   # sessions, then sold at the next open
    chase_atr: float            # not bought if it opens further than this above the signal's close
    weakness: str
    version: int = 1


STRATEGIES = {s.id: s for s in (
    Strategy("breakout", "52-week breakout", "Shares reaching a new one-year high on busy trading often keep rising for a while.",
             ("Highest close in 252 sessions, the first in 20", "At least 1.5 times normal volume", "Above its 200-day average", "Rose no more than 8% that day"),
             2.5, 5.0, 20, 0.5, "Many breakouts fail quickly, above all in a falling market."),
    Strategy("pullback", "Uptrend pullback", "A sharp short dip inside a long uptrend often recovers within days.",
             ("2-day RSI falls below 5", "Above its 200-day average, with the 50-day average above it too", "Higher than three months ago", "Fell no more than 8% that day"),
             2.5, 2.5, 10, 0.5, "The gain is small, so costs take much of it. A dip can also be the start of a real fall."),
    Strategy("momentum", "Momentum leaders", "Shares that led over the past year, leaving out the last month, have often kept leading.",
             ("Last session of the month", f"Among the {MOMENTUM_TOP} strongest of the 500 most traded, from 12 months ago to 1 month ago", "That return is above zero"),
             4.0, None, 21, 1.0, "Leaders can fall together and fast when the market turns."),
)}


def definition(strategy: Strategy) -> dict:
    """What the ledger keeps, so the numbers can't change without a new version."""
    return {**asdict(strategy), "conditions": list(strategy.conditions), "universe": [SIZE, LOWEST_PRICE, HISTORY]}


def code() -> str:
    """Fingerprint of the calculations, without comments and layout. All rules share them, so a change needs a new version of each."""
    return hashlib.sha256("\n".join(ast.unparse(ast.parse(inspect.getsource(f))) for f in (wilder, average_true_range, find, paise, on_day)).encode()).hexdigest()


def wilder(frame: pd.DataFrame, n: int) -> pd.DataFrame:
    return frame.ewm(alpha=1 / n, adjust=False, min_periods=n, ignore_na=True).mean()


def average_true_range(high: pd.DataFrame, low: pd.DataFrame, close: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    before = close.ffill().shift(1)
    reach = np.fmax(np.fmax((high - low).to_numpy(), (high - before).abs().to_numpy()), (low - before).abs().to_numpy())
    return wilder(pd.DataFrame(reach, close.index, close.columns), n)


def find(prices: dict[str, pd.DataFrame], eligible: pd.DataFrame, month_end: pd.Series) -> dict[str, dict]:
    """
    Every signal on every day. Each value uses only prices up to that day's close.

    prices: open, high, low, close and volume, days by share, in one share unit. `unit`, if given, is that price divided by
    the one printed on the day: a later split must not push an old price under the lowest allowed. Returns for each strategy the days and
    shares that signal (`hit`), the order of preference on a day (`order`, lowest first) and the measured evidence.
    """
    close, volume = prices["close"], prices["volume"]
    filled = close.ffill(limit=5)
    some = lambda n: int(n * 0.9)  # noqa: E731  a few missing days are allowed
    mean = lambda n: filled.rolling(n, min_periods=some(n)).mean()  # noqa: E731
    change = close / filled.shift(1) - 1
    long, middle = mean(200), mean(50)
    printed = close / prices["unit"] if "unit" in prices else close
    atr = average_true_range(prices["high"], prices["low"], close)
    ok = eligible & close.notna() & (printed >= LOWEST_PRICE) & (close.notna().rolling(HISTORY + 1, min_periods=1).sum() >= some(HISTORY)) & (atr > 0)

    top = filled.shift(1).rolling(HISTORY, min_periods=some(HISTORY)).max()
    new_high = close > top
    busy = volume / volume.shift(1).rolling(20, min_periods=18).median()
    first = new_high & (new_high.shift(1, fill_value=False).astype(float).rolling(20, min_periods=1).sum() == 0)
    breakout = ok & first & (busy >= 1.5) & (close > long) & (change <= 0.08)

    move = filled.diff()
    up, down = wilder(move.clip(lower=0), 2), wilder(-move.clip(upper=0), 2)
    rsi = (100 * up / (up + down)).where(up + down > 0)
    quarter = close / filled.shift(63) - 1
    pullback = ok & (rsi < 5) & (rsi.shift(1) >= 5) & (close > long) & (middle > long) & (quarter > 0) & (change >= -0.08)

    momentum = (filled.shift(21) / filled.shift(252) - 1).where(ok)
    place = momentum.rank(axis=1, ascending=False, method="first")
    leaders = ok & (place <= MOMENTUM_TOP) & (momentum > 0)
    leaders = leaders & np.repeat(month_end.reindex(close.index, fill_value=False).to_numpy()[:, None], close.shape[1], axis=1)

    return {
        "atr": atr, "close": close,
        "breakout": {"hit": breakout, "order": -busy, "evidence": [("Above the old one-year high", close / top - 1, "%"), ("Volume against normal", busy, "x"),
                                                                   ("Above the 200-day average", close / long - 1, "%"), ("Rise that day", change, "%")]},
        "pullback": {"hit": pullback, "order": rsi, "evidence": [("2-day RSI", rsi, ""), ("Above the 200-day average", close / long - 1, "%"),
                                                                 ("Three-month return", quarter, "%"), ("Five-day change", close / filled.shift(5) - 1, "%")]},
        "momentum": {"hit": leaders, "order": place, "evidence": [("Return, 12 months to 1 month ago", momentum, "%"), ("Place among the 500", place, "#"),
                                                                  ("Last month", close / filled.shift(21) - 1, "%"), ("Above the 200-day average", close / long - 1, "%")]},
    }


def paise(value: float) -> float:
    """Prices as quoted. Old prices of shares that split often are tiny in today's shares, so those keep more places."""
    return round(value, 2 if value >= LOWEST_PRICE else 6)


def on_day(found: dict, day: pd.Timestamp) -> list[dict]:
    """The signals of one day, best first within each strategy, with their price plan."""
    out = []
    for name, rule in STRATEGIES.items():
        row = found[name]["hit"].loc[day]
        for place, symbol in enumerate(found[name]["order"].loc[day][row[row].index].sort_values(kind="stable").index, 1):
            close, atr = float(found["close"].at[day, symbol]), float(found["atr"].at[day, symbol])
            stop = close - rule.stop_atr * atr
            if stop <= 0:
                continue
            out.append({"symbol": symbol, "strategy": name, "version": rule.version, "place": place, "close": paise(close), "atr": round(atr, 6 if close < LOWEST_PRICE else 4), "stop": paise(stop),
                        "target": paise(close + rule.target_atr * atr) if rule.target_atr else None, "limit": paise(close + rule.chase_atr * atr), "hold": rule.hold,
                        "evidence": [[label, round(float(table.at[day, symbol]), 4), unit] for label, table, unit in found[name]["evidence"]]})
    return out

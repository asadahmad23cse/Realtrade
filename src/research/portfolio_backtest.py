"""
Daily portfolio backtester shared by every market.

Timing rule: weights in row t use information up to the close of day t and are
traded at the open of day t+1. Overnight P&L on that day still belongs to the
old holdings. Costs are charged on every trade, both buying and selling.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd


@dataclass
class BacktestOutput:
    net: pd.Series        # daily return after costs
    gross: pd.Series      # daily return before costs
    turnover: pd.Series   # fraction of the portfolio traded (buys + sells)
    exposure: pd.Series   # sum of absolute holdings at the close
    delisted: int         # holdings closed because the stock stopped trading


def run(
    weights: pd.DataFrame,
    overnight: pd.DataFrame,
    total: pd.DataFrame,
    cost_per_side: float | pd.DataFrame,
    delist_return: float = -0.30,
    delist_after: int = 60,
) -> BacktestOutput:
    """
    weights   : target weights, row t decided after the close of day t. A row of all-NaN means "no rebalance".
    overnight : previous close to open return. NaN when the asset did not trade.
    total     : previous close to close return. NaN when the asset did not trade.
    An asset that does not trade for `delist_after` sessions is closed at `delist_return`.
    """
    if not (weights.index.equals(total.index) and overnight.index.equals(total.index)):
        raise ValueError("weights, overnight and total must share the same dates")
    if not (weights.columns.equals(total.columns) and overnight.columns.equals(total.columns)):
        raise ValueError("weights, overnight and total must share the same assets")
    target, night, full = (f.to_numpy(float) for f in (weights, overnight, total))
    cost = cost_per_side.reindex_like(weights).to_numpy(float) if isinstance(cost_per_side, pd.DataFrame) else None
    days, assets = target.shape
    traded = np.isfinite(full) & np.isfinite(night)
    held, idle = np.zeros(assets), np.zeros(assets, dtype=int)
    wanted: np.ndarray | None = None
    net, gross, turn, expo, delisted = np.zeros(days), np.zeros(days), np.zeros(days), np.zeros(days), 0
    for t in range(days):
        live = traded[t]
        idle = np.where(live, 0, idle + 1)
        ret_night = np.where(live, night[t], 0.0)
        gone = (idle == delist_after) & (held != 0)
        ret_night = np.where(gone, delist_return, ret_night)
        pnl_night = float(held @ ret_night)
        value = held * (1 + ret_night)
        value[gone] = 0.0
        delisted += int(gone.sum())
        base = max(1 + pnl_night, 1e-9)
        at_open = value / base
        fee = 0.0
        if wanted is not None:
            # Assets that are not trading cannot be bought or sold, so they keep their weight.
            goal = np.where(live, wanted, at_open)
            trade = np.abs(goal - at_open)
            fee = float(np.nansum(trade * (cost[t - 1] if cost is not None else cost_per_side)))
            turn[t] = trade.sum()
            at_open, wanted = goal, None
        ret_day = np.where(live, (1 + np.where(live, full[t], 0.0)) / (1 + np.where(live, night[t], 0.0)) - 1, 0.0)
        pnl_day = float(at_open @ ret_day)
        gross[t] = base * (1 + pnl_day) - 1
        net[t] = base * (1 - fee) * (1 + pnl_day) - 1
        held = at_open * (1 + ret_day) / max(1 + pnl_day, 1e-9)
        expo[t] = np.abs(held).sum()
        if np.isfinite(target[t]).any():
            wanted = np.nan_to_num(target[t])
    idx = weights.index
    return BacktestOutput(pd.Series(net, idx), pd.Series(gross, idx), pd.Series(turn, idx), pd.Series(expo, idx), delisted)


def newey_west_t(returns: pd.Series, lags: int | None = None) -> float:
    """t-statistic of the mean, allowing for autocorrelation."""
    x = returns.dropna().to_numpy(float)
    n = len(x)
    if n < 20 or x.std() == 0:
        return 0.0
    lags = int(4 * (n / 100) ** (2 / 9)) if lags is None else lags
    e = x - x.mean()
    variance = e @ e / n
    for lag in range(1, lags + 1):
        variance += 2 * (1 - lag / (lags + 1)) * (e[lag:] @ e[:-lag]) / n
    return float(x.mean() / np.sqrt(max(variance, 1e-18) / n))


def summarise(returns: pd.Series, periods_per_year: int = 252) -> dict:
    x = returns.dropna()
    if len(x) < 2:
        return {"n": len(x)}
    curve = (1 + x).cumprod()
    return {
        "n": len(x),
        "annual_return": float(curve.iloc[-1] ** (periods_per_year / len(x)) - 1) if curve.iloc[-1] > 0 else -1.0,
        "volatility": float(x.std() * np.sqrt(periods_per_year)),
        "sharpe": float(x.mean() / x.std() * np.sqrt(periods_per_year)) if x.std() > 0 else 0.0,
        "t_stat": newey_west_t(x),
        "max_drawdown": float((curve / curve.cummax().clip(lower=1.0) - 1).min()),
        "skew": float(x.skew()),
        "kurtosis": float(x.kurt() + 3),
    }


def assert_causal(
    signal: Callable[[dict[str, pd.DataFrame]], pd.DataFrame], data: dict[str, pd.DataFrame], cuts: int = 4, tol: float = 1e-9
) -> None:
    """Raise if any past signal value changes when later data is removed."""
    full = signal(data)
    for cut in np.linspace(len(full) * 0.5, len(full) - 2, cuts).astype(int):
        part = signal({k: v.iloc[: cut + 1] for k, v in data.items()})
        a = full.iloc[: cut + 1].to_numpy(float)
        b = part.reindex(columns=full.columns).to_numpy(float)
        same = (np.isnan(a) & np.isnan(b)) | (np.abs(a - b) <= tol * (1 + np.abs(a)))
        if not same.all():
            raise AssertionError(f"signal uses future data: {int((~same).sum())} values change when data after {full.index[cut]} is removed")

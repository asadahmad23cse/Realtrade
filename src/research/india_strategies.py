"""
Stock-selection rules to compare: broad, concentrated, fixed, dynamic and hybrid.

Every rule is long only, rebalances monthly, and sees only data up to the
decision day. Weights follow the convention in portfolio_backtest: NaN rows
mean "no rebalance".
"""

from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd

from src.research.india_panel import liquid_universe, month_ends

Panel = dict[str, pd.DataFrame]
MIN_HISTORY = 200  # trading days a stock must have traded in the past year


def _growth(ret: pd.DataFrame, window: int, skip: int = 0) -> pd.DataFrame:
    logs = np.log1p(ret.fillna(0.0).clip(lower=-0.95))
    return logs.rolling(window).sum().shift(skip)


def _volatility(ret: pd.DataFrame, window: int = 252) -> pd.DataFrame:
    return ret.fillna(0.0).rolling(window).std() * np.sqrt(252)


def _zscore(score: pd.DataFrame, universe: pd.DataFrame) -> pd.DataFrame:
    score = score.where(universe)
    return score.sub(score.mean(axis=1), axis=0).div(score.std(axis=1), axis=0).clip(-3, 3)


def eligible(panel: Panel, size: int = 200) -> pd.DataFrame:
    enough = panel["ret"].notna().rolling(252, min_periods=252).sum() >= MIN_HISTORY
    return liquid_universe(panel["turnover"], size) & enough


def scores(panel: Panel, universe: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Cross-sectional scores; higher is better."""
    ret = panel["ret"]
    vol = _volatility(ret)
    # Nifty200 Momentum 30 style: 6- and 12-month growth, each divided by volatility, skipping the last month.
    momentum = (_zscore(_growth(ret, 126, 21) / vol, universe) + _zscore(_growth(ret, 252, 21) / vol, universe)) / 2
    level = np.log1p(ret.fillna(0.0).clip(lower=-0.95)).cumsum()
    return {
        "momentum": momentum,
        "low_volatility": -_zscore(vol, universe),
        "reversal_1m": -_zscore(_growth(ret, 21), universe),
        "near_52w_high": _zscore(level - level.rolling(252).max(), universe),
        "volume_surge": _zscore(np.log(panel["turnover"].rolling(21, min_periods=10).mean()
                                        / panel["turnover"].rolling(252, min_periods=120).mean()), universe),
    }


def top(score: pd.DataFrame, count: int, dates: pd.DatetimeIndex) -> pd.DataFrame:
    """Equal weight in the `count` best stocks, decided on each date."""
    picked = score.loc[dates].rank(axis=1, ascending=False, method="first") <= count
    weights = picked.astype(float)
    weights = weights.div(weights.sum(axis=1).replace(0, np.nan), axis=0)
    return weights.reindex(score.index)


def equal_weight(universe: pd.DataFrame, dates: pd.DatetimeIndex) -> pd.DataFrame:
    weights = universe.loc[dates].astype(float)
    return weights.div(weights.sum(axis=1).replace(0, np.nan), axis=0).reindex(universe.index)


def core_list(panel: Panel, universe: pd.DataFrame, dates: pd.DatetimeIndex, count: int = 15, every: int = 36) -> pd.DataFrame:
    """Most-traded names, re-chosen only every `every` months: what "study the same companies for years" means without hindsight."""
    size = panel["turnover"].fillna(0.0).rolling(252).median().where(universe)
    rows, chosen = {}, None
    usable = [d for d in dates if universe.loc[d].any()]
    for i, day in enumerate(usable):
        if i % every == 0:
            chosen = size.loc[day].nlargest(count).index
        rows[day] = pd.Series(1.0, index=chosen)
    return pd.DataFrame(rows).T.reindex(columns=universe.columns).notna()


def rules(panel: Panel, size: int = 200) -> dict[str, Callable[[], pd.DataFrame]]:
    universe = eligible(panel, size)
    dates = month_ends(universe.index)
    dates = pd.DatetimeIndex([d for d in dates if universe.loc[d].sum() >= 50])
    score = scores(panel, universe)
    core = core_list(panel, universe, dates)
    blend = (score["momentum"] + score["low_volatility"]) / 2

    def watchlist(hold: int | None) -> pd.DataFrame:
        """Fixed core list; optionally only its strongest `hold` names."""
        members = core.reindex(universe.index).fillna(False).astype(bool)
        if hold is None:
            return equal_weight(members, dates)
        return top(score["momentum"].where(members), hold, dates)

    def hybrid() -> pd.DataFrame:
        """15 core + 10 strongest momentum + 5 largest volume surges. (Its 10 best by momentum would simply be momentum_10.)"""
        members = core.reindex(dates).fillna(False).astype(bool)
        rotating = score["momentum"].loc[dates].mask(members).rank(axis=1, ascending=False) <= 10
        taken = members | rotating
        emerging = score["volume_surge"].loc[dates].mask(taken).rank(axis=1, ascending=False) <= 5
        pool = (taken | emerging).reindex(universe.index).fillna(False).astype(bool)
        return equal_weight(pool, dates)

    return {
        "broad_equal_weight": lambda: equal_weight(universe, dates),
        "momentum_30": lambda: top(score["momentum"], 30, dates),
        "momentum_20": lambda: top(score["momentum"], 20, dates),
        "momentum_10": lambda: top(score["momentum"], 10, dates),
        "momentum_5": lambda: top(score["momentum"], 5, dates),
        "low_volatility_30": lambda: top(score["low_volatility"], 30, dates),
        "reversal_30": lambda: top(score["reversal_1m"], 30, dates),
        "near_high_30": lambda: top(score["near_52w_high"], 30, dates),
        "momentum_lowvol_30": lambda: top(blend, 30, dates),
        "momentum_lowvol_10": lambda: top(blend, 10, dates),
        "fixed_watchlist_15": lambda: watchlist(None),
        "fixed_watchlist_best5": lambda: watchlist(5),
        "hybrid_30": hybrid,
    }

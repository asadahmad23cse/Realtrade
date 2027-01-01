"""Turn raw NSE daily files into point-in-time return panels and a point-in-time liquid universe."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.data.nse_history import adjust_for_actions


def company_ids(frame: pd.DataFrame) -> pd.Series:
    """One permanent id per company: links ticker renames (same ISIN) and ISIN changes (same ticker)."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    pairs = frame[["symbol", "isin"]].drop_duplicates()
    for symbol, isin in pairs.itertuples(index=False):
        parent[find("I:" + isin)] = find("S:" + symbol)
    last_name = frame.drop_duplicates("symbol", keep="last").set_index("symbol")["date"]
    newest: dict[str, str] = {}
    for symbol in last_name.sort_values(kind="stable").index:
        newest[find("S:" + symbol)] = symbol
    return frame["symbol"].map({s: newest[find("S:" + s)] for s in pairs["symbol"].unique()})


def build(raw: pd.DataFrame, actions: pd.DataFrame, keep_top: int | None = None) -> dict[str, pd.DataFrame]:
    """
    Panels (date x company) of ret, overnight, turnover and suspect. NaN = not traded.

    `suspect` marks demerger days (the value handed to shareholders is missing from
    the price) and splits whose stated ratio does not fit the price. Their return is
    set to zero instead of being booked as a crash or a windfall. Ordinary crashes stay.
    """
    frame = raw[raw["isin"].astype(str).str.startswith("INE")].sort_values("date", kind="stable").copy()  # INE = company shares
    frame["company"] = company_ids(frame)
    frame = frame.sort_values("turnover").drop_duplicates(["date", "company"], keep="last")
    if keep_top:
        # Speed only: a company that never ranks this high can never be selected.
        ever = liquid_universe(frame.pivot(index="date", columns="company", values="turnover"), keep_top).any()
        frame = frame[frame["company"].isin(ever.index[ever])]
    frame = adjust_for_actions(frame, actions)
    demerger = (frame["scheme"] > 0) & (frame["ret_overnight"] < -0.05)
    misprint = (frame["split"] < 1) & (frame["ret"].abs() > 0.45)
    frame["suspect"] = (demerger | misprint).astype(float)
    frame.loc[demerger | misprint, ["ret", "ret_overnight"]] = 0.0
    names = {"ret": "ret", "overnight": "ret_overnight", "turnover": "turnover", "split": "split", "suspect": "suspect", "close": "close"}
    wide = {name: frame.pivot(index="date", columns="company", values=col) for name, col in names.items()}
    bad = ~np.isfinite(wide["ret"]) | ~np.isfinite(wide["overnight"])
    for name in ("ret", "overnight"):
        wide[name] = wide[name].mask(bad)
    return wide


def liquid_universe(turnover: pd.DataFrame, size: int = 200, window: int = 126) -> pd.DataFrame:
    """True where a stock was among the `size` most traded over the past `window` days, using only past data."""
    typical = turnover.fillna(0.0).rolling(window, min_periods=window).median()
    rank = typical.where(typical > 0).rank(axis=1, ascending=False)
    traded_today = turnover.notna()
    return (rank <= size) & traded_today


def month_ends(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Last session of each completed month (the final, possibly unfinished month is skipped)."""
    last = pd.Series(index, index=index).groupby([index.year, index.month]).max()
    return pd.DatetimeIndex(last.iloc[:-1])

"""
End-of-day figures for every NSE share, from the daily files already on this computer.

Nothing is downloaded here: NSE's terms bar automated collection without permission. If the newest file
is old, every figure keeps its own date and is shown as stale.
"""

from __future__ import annotations

import math
import threading
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from src.data import nse_actions, nse_history
from src.experiment.results_drift import DESIGN
from src.research.india_panel import company_ids

YEARS_SHOWN = 3
RESTRICTED = {"BE", "BZ"}
CRORE = 1e7


class NoData(RuntimeError):
    """The files needed aren't on this computer."""


def clean(value):
    """A number the page can show, or None. NaN must never reach the browser: it breaks the whole answer."""
    if value is None or (isinstance(value, (float, np.floating)) and not math.isfinite(value)):
        return None
    return value.item() if isinstance(value, np.generic) else value


def prepare(raw: pd.DataFrame, actions: pd.DataFrame) -> pd.DataFrame:
    """One row per company and day, with prices before a split or bonus restated in today's shares."""
    shares = raw[raw["isin"].astype(str).str.startswith("INE")].sort_values("date", kind="stable").copy()
    shares["company"] = company_ids(shares)
    shares = shares.sort_values("turnover", kind="stable").drop_duplicates(["date", "company"], keep="last")
    frame = nse_history.adjust_for_actions(shares, actions)
    later = frame["split"].iloc[::-1].groupby(frame["company"].iloc[::-1]).cumprod().iloc[::-1] / frame["split"]
    for name in ("open", "high", "low", "close"):
        frame[name] = frame[name] * later
    frame["volume"] = frame["volume"] / later
    previous = frame.groupby("company")["close"].shift(1)
    frame["change"] = frame["close"] / previous - 1
    frame["suspect"] = ((frame["scheme"] > 0) & (frame["change"] < -0.05)) | ((frame["split"] < 1) & (frame["change"].abs() > 0.45))
    return frame.set_index("date")


def summarise(frame: pd.DataFrame) -> pd.DataFrame:
    """Latest figures for every company that traded in the newest session."""
    last = frame.index.max()
    wide = {name: frame.pivot(columns="company", values=name) for name in ("close", "volume", "turnover", "suspect")}
    close, latest = wide["close"], frame.loc[last].set_index("company")
    filled = close.ffill()

    def since(days: int, skip: int = 0) -> pd.Series:
        return filled.iloc[-1 - skip] / close.iloc[-1 - days] - 1 if len(close) > days else pd.Series(np.nan, close.columns)

    out = latest[["symbol", "isin", "series", "open", "high", "low", "close", "change", "volume", "turnover"]].copy()
    out["sessions"] = close.notna().sum()
    out["relative_volume"] = latest["volume"] / wide["volume"].iloc[-21:-1].median()
    out["turnover_median"] = wide["turnover"].fillna(0).tail(DESIGN["turnover_sessions"]).median()
    out["turnover_rank"] = out["turnover_median"].rank(ascending=False, method="first").astype(int)
    for name, days in (("week", 5), ("month", 21), ("quarter", 63), ("year", 252)):
        out[name] = since(days)
    first, skip = DESIGN["momentum_sessions"]
    out["momentum"] = since(first, skip)
    out["volatility"] = np.log(close / close.shift(1)).tail(60).std() * np.sqrt(252)
    year = close.tail(252)
    out["from_high"] = latest["close"] / year.max() - 1
    out["from_low"] = latest["close"] / year.min() - 1
    out["above_200"] = (latest["close"] > close.tail(200).mean().reindex(latest.index)).where(out["sessions"] >= 200)
    out["suspect"] = wide["suspect"].tail(252).fillna(False).astype(bool).any()
    return out


def flags(row) -> list[str]:
    found = []
    if row["series"] in RESTRICTED:
        found.append("Restricted trading")
    if row["turnover_median"] < CRORE:
        found.append("Hard to trade")
    if row["suspect"]:
        found.append("Demerger or unclear split")
    if row["sessions"] < 252:
        found.append("Short history")
    if abs(row["change"]) > 0.2:
        found.append("Moved over 20%: check for a corporate action")
    return found


def checks(row) -> list[dict]:
    """Why a share is, or isn't, in the group the results experiment would study. These are its registered rules."""
    size = DESIGN["universe_size"]
    return [
        {"rule": f"Among the {size} most traded shares", "passed": bool(row["turnover_rank"] <= size),
         "detail": f"Rank {row['turnover_rank']:,} by median daily value over {DESIGN['turnover_sessions']} sessions"},
        {"rule": "Normal trading, not a restricted series", "passed": row["series"] not in RESTRICTED, "detail": f"Series {row['series']}"},
        {"rule": "Results published at a known time", "passed": None, "detail": "No allowed source of exact results times is connected"},
    ]


class Nse:
    def __init__(self, folder: Path | None = None, actions: Path | None = None):
        self.folder, self.actions_folder = folder or nse_history.CACHE, actions or nse_actions.CACHE
        self._lock, self._loaded, self._stamp = threading.Lock(), None, None

    def _files(self) -> list[Path]:
        return sorted(self.folder.glob("[0-9]" * 4 + ".csv.gz"))[-YEARS_SHOWN:]

    def load(self) -> dict:
        files = self._files()
        if not files:
            raise NoData("No NSE daily files on this computer")
        stamp = [(f.name, f.stat().st_mtime) for f in files]
        with self._lock:
            if self._stamp != stamp:
                years = [int(f.name[:4]) for f in files]
                known = [y for y in years if (self.actions_folder / f"{y}.csv.gz").exists()]
                if not known:  # unadjusted prices would show every split as a crash
                    raise NoData("NSE's corporate action files are missing, so prices can't be adjusted")
                actions = nse_actions.load(known, self.actions_folder)
                frame = prepare(nse_history.load(years, self.folder), actions)
                table = summarise(frame)
                self._loaded = {"frame": frame, "table": table, "actions": actions, "date": frame.index.max().date(),
                                "by_company": dict(list(frame.groupby("company"))), "by_symbol": dict(zip(table["symbol"], table.index))}
                self._stamp = stamp
            return self._loaded

    def newest(self) -> date | None:
        """The newest day on file, without waiting for a load that is still running."""
        return self._loaded["date"] if self._loaded else None

    def company(self, symbol: str) -> str:
        found = self.load()["by_symbol"].get(symbol)
        if found is None:
            raise NoData(f"{symbol} did not trade on the newest day on file")
        return found

    def rows(self, names: dict[str, str]) -> list[dict]:
        out = []
        size = DESIGN["universe_size"]
        for row in self.load()["table"].to_dict("records"):
            studied = row["turnover_rank"] <= size and row["series"] not in RESTRICTED
            out.append({k: clean(v) for k, v in row.items() if k != "isin"} | {
                "name": names.get(row["symbol"], ""), "flags": flags(row), "studied": studied})
        return out

    def row(self, symbol: str) -> dict:
        row = self.load()["table"].loc[self.company(symbol)].to_dict()
        return {k: clean(v) for k, v in row.items()} | {"flags": flags(row), "checks": checks(row)}

    def candles(self, symbol: str, weekly: bool = False) -> list[list]:
        frame = self.load()["by_company"][self.company(symbol)]
        if weekly:
            how = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
            stamps = frame.index.to_series()
            weeks = stamps.dt.to_period("W-SUN")
            frame = frame.assign(day=stamps).groupby(weeks.to_numpy()).agg({**how, "day": "last"}).set_index("day")
        frame = frame[(frame[["open", "high", "low", "close"]] > 0).all(axis=1)]
        return [[int(t.timestamp()), *(round(float(x), 2) for x in row)]
                for t, row in zip(frame.index, frame[["open", "high", "low", "close", "volume"]].to_numpy())]

    def company_actions(self, symbol: str) -> list[dict]:
        loaded = self.load()
        names = set(loaded["by_company"][self.company(symbol)]["symbol"])
        found = loaded["actions"][loaded["actions"]["symbol"].isin(names)].sort_values("ex_date", ascending=False)
        return [describe(r) for r in found.to_dict("records")]

    def coming_actions(self, today: date, symbols: set[str]) -> list[dict]:
        actions = self.load()["actions"]
        found = actions[(actions["ex_date"].dt.date >= today) & actions["symbol"].isin(symbols)].sort_values("ex_date")
        return [describe(r) for r in found.to_dict("records")]

    def breadth(self) -> dict:
        """Ordinary shares worth trading: the group the experiment would study, so tiny shares can't drown the picture."""
        loaded = self.load()
        table, frame = loaded["table"], loaded["frame"]
        group = table[table["turnover_rank"] <= DESIGN["universe_size"]]
        change = frame[frame["company"].isin(group.index)].pivot(columns="company", values="change").tail(60)
        share = (change > 0).sum(axis=1) / change.notna().sum(axis=1)
        return {"companies": len(group), "up": int((group["change"] > 0).sum()), "down": int((group["change"] < 0).sum()),
                "flat": int((group["change"] == 0).sum()), "above_200": clean(group["above_200"].astype(float).mean()),
                "new_highs": int((group["from_high"] >= 0).sum()), "new_lows": int((group["from_low"] <= 0).sum()),
                "median_change": clean(group["change"].median()),
                "history": [[int(t.timestamp()), round(float(v), 4)] for t, v in share.items()]}


def describe(row: dict) -> dict:
    kind = "split" if row["factor"] != 1 else "dividend" if row["dividend"] > 0 else "scheme" if row["scheme"] else "other"
    return {"symbol": row["symbol"], "ex_date": row["ex_date"].date().isoformat(), "kind": kind, "text": row["purpose"],
            "dividend": clean(row["dividend"]), "time": int(row["ex_date"].timestamp())}

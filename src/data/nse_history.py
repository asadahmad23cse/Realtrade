"""
Survivorship-free NSE daily history built from the exchange's own daily files.

Every file lists each security that traded that day, so companies that were
later delisted, merged or went bust stay in the history. Prices arrive raw;
`adjust_for_actions` removes splits and bonuses using NSE's stated corporate actions.

Downloads are off: NSE's terms (https://www.nseindia.com/nse-terms-of-use) bar automated
collection without permission. Files already on disk can still be read.

Failures raise. Missing data is never replaced with a neutral value.
"""

from __future__ import annotations

import io
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

BASE = "https://nsearchives.nseindia.com/content"
UDIFF_START = date(2024, 7, 8)  # NSE replaced the old file format on this date
SERIES = {"EQ", "BE", "BZ"}  # BE/BZ = restricted trading, where failing companies usually end up
TEXT = ["symbol", "isin", "series"]
COLUMNS = ["date", "symbol", "isin", "series", "open", "high", "low", "close", "volume", "turnover"]
CACHE = Path("data/research/nse")


# Price multipliers of common Indian splits and bonuses, used only when NSE states an action without its ratio.
STANDARD_RATIOS = np.array(sorted({1/2, 1/3, 1/4, 1/5, 1/6, 1/8, 1/10, 1/20, 2/3, 2/5, 3/4, 4/5}))


PERMISSION_VARIABLE = "NSE_PERMISSION_REFERENCE"


class NsePermissionError(RuntimeError):
    """Raised before any request when no permission from NSE is on record."""


def has_permission() -> bool:
    return bool(os.environ.get(PERMISSION_VARIABLE, "").strip())


def require_permission() -> None:
    if not has_permission():
        raise NsePermissionError(
            "NSE's terms bar automated downloads without permission. With written permission, "
            f"set {PERMISSION_VARIABLE} to its reference (letter or licence number)."
        )


def file_url(day: date) -> str:
    if day >= UDIFF_START:
        return f"{BASE}/cm/BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    mon = day.strftime("%b").upper()
    return f"{BASE}/historical/EQUITIES/{day.year}/{mon}/cm{day:%d}{mon}{day.year}bhav.csv.zip"


def parse_bhavcopy(raw: bytes, day: date) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        frame = pd.read_csv(io.BytesIO(archive.read(archive.namelist()[0])))
    frame.columns = [str(c).strip() for c in frame.columns]
    if "TckrSymb" in frame.columns:
        names = {"TckrSymb": "symbol", "ISIN": "isin", "SctySrs": "series", "OpnPric": "open", "HghPric": "high",
                 "LwPric": "low", "ClsPric": "close", "TtlTradgVol": "volume", "TtlTrfVal": "turnover"}
    else:
        names = {"SYMBOL": "symbol", "ISIN": "isin", "SERIES": "series", "OPEN": "open", "HIGH": "high",
                 "LOW": "low", "CLOSE": "close", "TOTTRDQTY": "volume", "TOTTRDVAL": "turnover"}
    frame = frame.rename(columns=names)
    missing = set(names.values()) - set(frame.columns)
    if missing:
        raise ValueError(f"NSE file for {day} is missing columns {sorted(missing)}")
    frame["series"] = frame["series"].astype(str).str.strip()
    frame = frame[frame["series"].isin(SERIES)].copy()
    frame["date"] = pd.Timestamp(day)
    return frame[COLUMNS]


def fetch_day(day: date, session: requests.Session) -> pd.DataFrame | None:
    """Return the day's file, or None when NSE published none (a holiday)."""
    require_permission()
    for attempt in range(4):
        try:
            resp = session.get(file_url(day), timeout=20)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return parse_bhavcopy(resp.content, day)
        except (requests.RequestException, zipfile.BadZipFile):
            if attempt == 3:
                raise
            time.sleep(1.5 * (attempt + 1))
    return None


def download_year(year: int, cache: Path = CACHE, workers: int = 5, today: date | None = None) -> Path:
    """Download one calendar year into a single compressed file (skipped if already there)."""
    target = cache / f"{year}.csv.gz"
    if target.exists():
        return target
    require_permission()
    cache.mkdir(parents=True, exist_ok=True)
    today = today or date.today()
    days = [date(year, 1, 1) + timedelta(days=i) for i in range(366)]
    # Weekends are kept: NSE holds occasional special sessions.
    days = [d for d in days if d.year == year and d < today]
    session = requests.Session()
    session.headers["User-Agent"] = "research-client/1.0"
    with ThreadPoolExecutor(workers) as pool:
        frames = [f for f in pool.map(lambda d: fetch_day(d, session), days) if f is not None]
    if not frames:
        raise RuntimeError(f"NSE returned no files for {year}")
    temp = target.with_suffix(".tmp")
    pd.concat(frames, ignore_index=True).to_csv(temp, index=False, compression="gzip")
    temp.replace(target)
    return target


def load(years, cache: Path = CACHE) -> pd.DataFrame:
    with ThreadPoolExecutor(4) as pool:
        frames = list(pool.map(lambda y: pd.read_csv(cache / f"{y}.csv.gz", parse_dates=["date"], dtype=dict.fromkeys(TEXT, "category")), years))
    for frame in frames:  # each name is stored once instead of once a day, which saves over a gigabyte on the full history
        names = frame.columns.intersection(TEXT)
        frame[names] = frame[names].astype("str")
    return pd.concat(frames, ignore_index=True)


def implied_ratio(gap: np.ndarray) -> np.ndarray:
    """Nearest standard ratio to an opening gap (open / previous close), or 1.0 if none fits within 10%."""
    nearest = STANDARD_RATIOS[np.abs(np.log(gap[:, None] / STANDARD_RATIOS[None, :])).argmin(axis=1)]
    return np.where((gap < 0.85) & (np.abs(np.log(gap / nearest)) < 0.10), nearest, 1.0)


def adjust_for_actions(frame: pd.DataFrame, actions: pd.DataFrame) -> pd.DataFrame:
    """
    Add `split`, `dividend`, `ret` (close to close) and `ret_overnight` (close to open).

    `actions` comes from nse_actions.load. Splits and bonuses are removed and cash
    dividends are added back. Returns are stored instead of back-adjusted prices,
    so no past value changes when a later split happens. An ex-date on which the
    stock did not trade is applied on its next trading day.

    `symbol` must be the ticker in use that day; `company` (optional) the permanent id.
    """
    key = "company" if "company" in frame.columns else "symbol"
    frame = frame.sort_values([key, "date"], kind="stable").reset_index(drop=True)
    days = frame[["symbol", "date"]].rename(columns={"date": "traded"}).sort_values("traded", kind="stable")
    events = pd.merge_asof(
        actions.sort_values("ex_date", kind="stable"), days, left_on="ex_date", right_on="traded",
        by="symbol", direction="forward", tolerance=pd.Timedelta(days=15),
    ).dropna(subset=["traded"])
    events = events.groupby(["symbol", "traded"], as_index=False).agg(
        split=("factor", "prod"), dividend=("dividend", "sum"), scheme=("scheme", "max"), unclear=("unclear", "max"))
    frame = frame.merge(events, left_on=["symbol", "date"], right_on=["symbol", "traded"], how="left").drop(columns="traded")
    frame = frame.fillna({"split": 1.0, "dividend": 0.0, "scheme": 0.0, "unclear": 0.0})
    grouped = frame.groupby(key, sort=False)
    prev = grouped["close"].shift(1)
    # A new ISIN is issued on a face-value split, so it also marks an action the bulletin left out.
    new_isin = grouped["isin"].shift(1).ne(frame["isin"]) if "isin" in frame.columns else False
    check = ((frame["unclear"] > 0) | new_isin) & (frame["split"] == 1.0) & (prev > 0) & (frame["open"] > 0)
    frame.loc[check, "split"] = implied_ratio((frame.loc[check, "open"] / prev[check]).to_numpy(float))
    # A dividend above 20% of the price is usually a misread line: accept it only if the price really fell by that much.
    fits = ((frame["open"] + frame["dividend"]) / prev - 1).abs() < 0.15
    cash = frame["dividend"].where((frame["dividend"] < 0.2 * prev) | fits, 0.0)
    base = prev * frame["split"]
    frame["ret"] = (frame["close"] + cash) / base - 1.0
    frame["ret_overnight"] = (frame["open"] + cash) / base - 1.0
    return frame

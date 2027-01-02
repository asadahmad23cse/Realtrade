"""
Splits, bonuses, dividends and demergers as stated in NSE's own daily bulletin.

The bulletin announces actions days before the ex-date, so reading two issues a
week covers them. This replaces guessing splits from price jumps, which was
wrong or incomplete for about a third of events when checked against Yahoo.
"""

from __future__ import annotations

import csv
import io
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

from src.data.nse_history import require_permission

URL = "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR{:%d%m%y}.zip"
CACHE = Path("data/research/nse_actions")
_NUM = r"(\d+(?:\.\d+)?)"
_AMOUNT = r"\d+(?:\.\d+)?"
_DIVIDEND = r"DIV|DV(?!R)"  # a DVR is a class of share


_SPLIT = r"SPLI?T|FV\s*SPL(?!\s*DIV)|SUB-?DIV|CONSOL"


def parse_purpose(text: str) -> dict[str, float]:
    """
    Price multipliers and cash dividend per share stated in a PURPOSE field.

    "BONUS 1:3" means one new share for three held, so the price falls to 3/4.
    `unclear` marks a bonus or split whose ratio NSE cut off.
    """
    t = str(text).upper()
    bonus = split = 1.0
    unclear = False
    if re.search(r"\bBON", t) and not re.search("DEBENTURE|PREF|NCRPS|NCD", t):
        found = re.search(rf"\bBON(?:US)?[^0-9]*{_NUM}\s*:\s*{_NUM}", t)
        if found and float(found[1]) + float(found[2]) > 0:
            bonus = float(found[2]) / (float(found[1]) + float(found[2]))
        else:
            unclear = True
    marker = re.search(_SPLIT, t)
    if marker:
        found = re.search(rf"{_NUM}[^0-9]*?TO?\s*(?:R[SE]?\.?)?\s*{_NUM}", t[marker.end():])
        if found and float(found[1]) > 0 and float(found[2]) > 0:
            split = float(found[2]) / float(found[1])
        else:
            unclear = True
    cash = 0.0
    word = re.search(_DIVIDEND, t)
    if word:
        stated = t[word.start(): marker.start() if marker and marker.start() > word.start() else None]
        for amounts in re.findall(rf"R[SE]\.?\s*({_AMOUNT}(?:\s*[&+]\s*{_AMOUNT})*)", stated):  # "RS 75 & 25" is two dividends
            cash += sum(map(float, re.findall(_AMOUNT, amounts)))
    scheme = bool(re.search(r"DEMERG|ARRANG|SPIN", t))
    return {"bonus": bonus, "split": split, "dividend": cash, "scheme": float(scheme), "unclear": float(unclear)}


class EmptyBulletin(ValueError):
    """NSE published the bulletin with no corporate-action table."""


def parse_bulletin(raw: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        name = next(n for n in archive.namelist() if n.lower().split("/")[-1].startswith("bc"))
        rows = [r for r in csv.reader(io.StringIO(archive.read(name).decode("latin1"))) if any(c.strip() for c in r)]
    if not rows:
        raise EmptyBulletin(name)
    head, width = [c.strip() for c in rows[0]], len(rows[0])
    # A stray comma in the company name shifts later columns, so merge the overflow back into the name.
    fixed = [r[:2] + [",".join(r[2: len(r) - width + 3])] + r[len(r) - width + 3:] for r in rows[1:] if len(r) >= width]
    frame = pd.DataFrame(fixed, columns=head, dtype=str)
    ex = frame["EX_DT"].fillna("").str.strip()
    parsed = pd.to_datetime(ex, format="%d/%m/%Y", errors="coerce")
    parsed = parsed.fillna(pd.to_datetime(ex, format="%Y-%m-%d", errors="coerce"))
    out = pd.DataFrame({"symbol": frame["SYMBOL"].str.strip(), "series": frame["SERIES"].str.strip(),
                        "ex_date": parsed, "purpose": frame["PURPOSE"].str.strip()})
    return out[out["series"].isin({"EQ", "BE", "BZ"})].dropna(subset=["ex_date"])


def _issue(day: date, session: requests.Session) -> pd.DataFrame | None:
    require_permission()
    for shift in range(3):  # a holiday: take the next issue instead
        for attempt in range(4):
            try:
                resp = session.get(URL.format(day + timedelta(days=shift)), timeout=30)
                if resp.status_code == 404:
                    break
                resp.raise_for_status()
                return parse_bulletin(resp.content)
            except EmptyBulletin:
                break
            except (requests.RequestException, zipfile.BadZipFile):
                if attempt == 3:
                    raise
                time.sleep(1.5 * (attempt + 1))
    return None


def download_year(year: int, cache: Path = CACHE, workers: int = 6) -> Path:
    target = cache / f"{year}.csv.gz"
    if target.exists():
        return target
    require_permission()
    cache.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers["User-Agent"] = "research-client/1.0"
    days = [date(year, 1, 1) + timedelta(days=i) for i in range(366)]
    days = [d for d in days if d.year == year and d < date.today() and d.weekday() in (0, 3)]
    with ThreadPoolExecutor(workers) as pool:
        frames = [f for f in pool.map(lambda d: _issue(d, session), days) if f is not None]
    if not frames:
        raise RuntimeError(f"NSE returned no bulletins for {year}")
    out = pd.concat(frames).drop_duplicates(["symbol", "ex_date", "purpose"]).drop(columns="series")
    temp = target.with_suffix(".tmp")
    out.to_csv(temp, index=False, compression="gzip")
    temp.replace(target)
    return target


def load(years, cache: Path = CACHE) -> pd.DataFrame:
    """One row per company and ex-date with the combined multiplier and dividend."""
    raw = pd.concat([pd.read_csv(cache / f"{y}.csv.gz", parse_dates=["ex_date"]) for y in years])
    raw = raw.drop_duplicates(["symbol", "ex_date", "purpose"])
    parsed = pd.DataFrame([parse_purpose(p) for p in raw["purpose"]], index=raw.index)
    both = pd.concat([raw, parsed], axis=1)
    # The same event is often worded twice, so take the strongest statement of each kind, then combine the kinds.
    out = both.groupby(["symbol", "ex_date"], as_index=False).agg(
        bonus=("bonus", "min"), split=("split", "min"), dividend=("dividend", "max"), scheme=("scheme", "max"),
        unclear=("unclear", "max"), purpose=("purpose", " | ".join))
    out["factor"] = out["bonus"] * out["split"]
    out["unclear"] = out["unclear"].where(out["factor"] == 1.0, 0.0)
    return out.drop(columns=["bonus", "split"])

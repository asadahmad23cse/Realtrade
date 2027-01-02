"""
Delayed prices and company profiles from Yahoo Finance. Unofficial, for reading only, never used by the experiment.

Every answer keeps the time of its newest price. A failed request returns the last good answer, marked as
such, or an explanation. It never returns zero or an invented value.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta

import pandas as pd

from src.dashboard.terminal.nse import clean
from src.risk.india_charges import IST

logger = logging.getLogger(__name__)

INDICES = {"^NSEI": "Nifty 50", "^CNX200": "Nifty 200", "^CRSLDX": "Nifty 500", "^NSEBANK": "Bank Nifty", "^BSESN": "Sensex", "^INDIAVIX": "India VIX"}
SECTORS = {"^CNXIT": "IT", "^CNXAUTO": "Auto", "^CNXPHARMA": "Pharma", "^CNXFMCG": "FMCG", "^CNXMETAL": "Metal", "^CNXREALTY": "Realty",
           "^CNXENERGY": "Energy", "^CNXPSUBANK": "PSU banks", "^CNXINFRA": "Infrastructure", "NIFTY_FIN_SERVICE.NS": "Financials"}
FRAMES = {"5m": ("5d", 300), "15m": ("1mo", 900), "1h": ("3mo", 3600)}
PROFILE = {"marketCap": "market_cap", "trailingPE": "pe", "priceToBook": "pb", "returnOnEquity": "roe", "debtToEquity": "debt_to_equity",
           "operatingMargins": "operating_margin", "profitMargins": "profit_margin", "dividendYield": "dividend_yield_percent",
           "heldPercentInsiders": "promoters_and_insiders", "heldPercentInstitutions": "institutions"}
STATEMENT = {"revenue": ("Total Revenue", "Operating Revenue"), "operating_income": ("Operating Income",),
             "net_income": ("Net Income",), "eps": ("Diluted EPS", "Basic EPS")}


class Unavailable(RuntimeError):
    """Yahoo didn't give a usable answer."""


def tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """Complete bars only. Yahoo often sends the newest day without a closing price."""
    frame = frame[["Open", "High", "Low", "Close", "Volume"]].astype(float)
    return frame[(frame[["Open", "High", "Low", "Close"]] > 0).all(axis=1)].sort_index()


class Yahoo:
    def __init__(self, download: Callable | None = None, ticker: Callable | None = None, clock: Callable[[], float] = time.monotonic):
        self._download, self._ticker, self._clock = download, ticker, clock
        self._lock, self._kept = threading.Lock(), {}
        self.last_success: datetime | None = None
        self.last_error: dict | None = None

    def _call(self, name: str, *args, **options):
        import yfinance  # type: ignore[import]

        given = self._download if name == "download" else self._ticker
        return (given or getattr(yfinance, name))(*args, **options)

    def _remember(self, key: tuple, seconds: float, make: Callable[[], dict]) -> dict:
        """One request at a time: yfinance isn't safe to call from several threads."""
        kept = self._kept.get(key)
        if kept and self._clock() < kept[0]:
            return kept[1]
        with self._lock:
            kept = self._kept.get(key)
            if kept and self._clock() < kept[0]:
                return kept[1]
            try:
                answer = make()
                self.last_success = datetime.now(IST)
            except Exception as error:  # yfinance raises many kinds
                text = str(error) or type(error).__name__
                logger.warning("Yahoo %s: %s", key, text)
                self.last_error = {"at": datetime.now(IST).isoformat(timespec="seconds"), "request": " ".join(map(str, key)), "message": text[:200]}
                answer = {**kept[1], "old_answer": True} if kept and "error" not in kept[1] else {"error": text[:200]}
                seconds = 30
            self._kept[key] = (self._clock() + seconds, answer)
            return answer

    def _bars(self, ticker: str, **options) -> pd.DataFrame:
        frame = self._call("download", ticker, progress=False, auto_adjust=False, multi_level_index=False, timeout=10, **options)
        frame = tidy(frame) if frame is not None and len(frame) else pd.DataFrame()
        if frame.empty:
            raise Unavailable("Yahoo has no prices for this symbol")
        return frame

    def indices(self, seconds: float = 120) -> dict:
        """Every index with its latest value, the day before it and a month of closes."""
        def make() -> dict:
            names = {**INDICES, **SECTORS}
            options = {"progress": False, "auto_adjust": False, "group_by": "ticker", "timeout": 15}
            days = self._call("download", list(names), period="3mo", interval="1d", **options)
            bars = self._call("download", list(names), period="5d", interval="5m", **options)
            out = {}
            for ticker, name in names.items():
                try:
                    closes = days[ticker]["Close"].dropna()
                    closes.index = pd.DatetimeIndex(closes.index).tz_localize(None).normalize()
                except KeyError:
                    continue
                source = "daily close"
                try:
                    latest = tidy(bars[ticker])["Close"]
                    when = latest.index[-1].tz_convert(IST)
                    if len(closes) and when.date() > closes.index[-1].date():  # the daily close isn't out yet
                        closes.loc[pd.Timestamp(when.date())] = latest.iloc[-1]
                        source = f"5-minute bar, {when:%H:%M}"
                except (KeyError, IndexError, ValueError):
                    pass
                if len(closes) < 2:
                    continue
                out[ticker] = {"name": name, "value": float(closes.iloc[-1]), "change": float(closes.iloc[-1] / closes.iloc[-2] - 1),
                               "month": float(closes.iloc[-1] / closes.iloc[-22] - 1) if len(closes) > 22 else None,
                               "low": float(closes.min()), "high": float(closes.max()),
                               "date": closes.index[-1].date().isoformat(), "source": source, "recent": [round(float(x), 2) for x in closes.tail(22)]}
            if not out:
                raise Unavailable("Yahoo returned no index values")
            return {"values": out}
        return self._remember(("indices",), seconds, make)

    def candles(self, symbol: str, frame: str) -> dict:
        period, seconds = FRAMES[frame]

        def make() -> dict:
            bars = self._bars(f"{symbol}.NS", interval=frame, period=period)
            bars.index = bars.index.tz_convert(IST)
            return {"candles": [[int(t.timestamp()), *(round(float(x), 2) for x in row)] for t, row in zip(bars.index, bars.to_numpy())],
                    "date": bars.index[-1].date().isoformat(), "last": bars.index[-1].isoformat()}
        return self._remember(("candles", symbol, frame), min(seconds, 120), make)

    def daily(self, symbols: list[str], start: date, through: date) -> dict[str, pd.DataFrame]:
        """
        Daily bars of many NSE shares, adjusted for splits only, days by share. Raises when Yahoo has nothing.

        A missing newest close is filled with the day's last 5-minute price, and marked in `estimated`.
        """
        tickers = [f"{s}.NS" for s in symbols]
        options = {"progress": False, "auto_adjust": False, "group_by": "ticker", "timeout": 20}

        def pick(frame: pd.DataFrame, name: str) -> pd.DataFrame:
            return frame.xs(name, axis=1, level=1).rename(columns=lambda c: c.removesuffix(".NS")).astype(float)

        with self._lock:
            days = self._call("download", tickers, start=start.isoformat(), end=(through + timedelta(days=1)).isoformat(), interval="1d", actions=True, **options)
            if days is None or days.empty:
                raise Unavailable("Yahoo returned no daily prices")
            days.index = pd.DatetimeIndex(days.index).tz_localize(None).normalize()
            out = {name.lower(): pick(days, name) for name in ("Open", "High", "Low", "Close", "Volume")}
            out["dividend"] = pick(days, "Dividends").fillna(0.0) if "Dividends" in days.columns.get_level_values(1) else out["close"] * 0.0
            missing = out["close"].isna() & out["open"].notna() & out["high"].notna() & out["low"].notna()
            out["estimated"] = missing & False
            if missing.iloc[-1].any():
                last = pick(self._call("download", tickers, period="5d", interval="5m", **options), "Close")
                last = last.groupby(last.index.tz_convert(IST).date).last()
                last.index = pd.DatetimeIndex(last.index)
                found = last.reindex(index=out["close"].index, columns=out["close"].columns).where(missing).clip(out["low"], out["high"])
                out["close"], out["estimated"] = out["close"].fillna(found), found.notna()
        self.last_success = datetime.now(IST)
        for name in ("open", "high", "low", "close", "volume"):
            out[name] = out[name].where(out["close"].notna())
        return out

    def benchmark(self) -> dict:
        def make() -> dict:
            bars = self._bars("^CRSLDX", interval="1d", period="3y")
            return {"line": [[int(pd.Timestamp(t).tz_localize(None).normalize().timestamp()), round(float(c), 2)] for t, c in bars["Close"].items()]}
        return self._remember(("benchmark",), 3600, make)

    def profile(self, symbol: str) -> dict:
        def make() -> dict:
            ticker = self._call("Ticker", f"{symbol}.NS")
            info = ticker.info or {}
            if not info.get("longName") and not info.get("shortName"):
                raise Unavailable("Yahoo has no profile for this company")
            quarters = []
            try:
                statement = ticker.quarterly_income_stmt
                for end in statement.columns:
                    row = {}
                    for ours, lines in STATEMENT.items():
                        found = [clean(float(statement.at[line, end])) for line in lines if line in statement.index]
                        row[ours] = next((v for v in found if v is not None), None)
                    if any(v is not None for v in row.values()):
                        quarters.append({"period_end": pd.Timestamp(end).date().isoformat(), **row})
            except Exception as error:  # the statement is optional
                logger.info("No statement for %s: %s", symbol, error)
            return {"name": info.get("longName") or info.get("shortName"), "sector": info.get("sector"), "industry": info.get("industry"),
                    "website": info.get("website"), "summary": info.get("longBusinessSummary"), "currency": info.get("financialCurrency"),
                    "figures": {ours: clean(info.get(theirs)) for theirs, ours in PROFILE.items()},
                    "quarters": sorted(quarters, key=lambda q: q["period_end"], reverse=True), "fetched_at": datetime.now(IST).isoformat(timespec="seconds")}
        return self._remember(("profile", symbol), 12 * 3600, make)


def newest(values: dict) -> date | None:
    days = [date.fromisoformat(v["date"]) for v in values.values()]
    return max(days) if days else None

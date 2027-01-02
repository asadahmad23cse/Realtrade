"""
Daily prices from Upstox, read-only.

Needs UPSTOX_ANALYTICS_TOKEN, the read-only token created in the Upstox developer page.
It cannot place orders. Upstox allows private storage, research and paper trading, but not
sharing the data: https://upstox.com/developer/api-documentation/api-usage-policy
"""

from __future__ import annotations

import gzip
import json
import os
import time
from datetime import date
from urllib.parse import quote

import pandas as pd
import requests

from src.experiment.corporate_actions import Action, parse_upstox
from src.experiment.results_drift import Prices
from src.risk.india_charges import IST

API = "https://api.upstox.com/v3/historical-candle"
ACTIONS = "https://api.upstox.com/v2/fundamentals"
MARKET_INDEX = "NSE_INDEX|Nifty 500"
INSTRUMENTS = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
TOKEN = "UPSTOX_ANALYTICS_TOKEN"
COLUMNS = ["time", "open", "high", "low", "close", "volume", "open_interest"]


class PriceError(RuntimeError):
    """Prices could not be read. Nothing is guessed or filled in."""


def parse_candles(body: dict) -> pd.DataFrame:
    if body.get("status") != "success":
        raise PriceError(f"Upstox answered: {body.get('errors') or body.get('status')}")
    frame = pd.DataFrame(body["data"]["candles"], columns=COLUMNS)
    frame.index = pd.DatetimeIndex([pd.Timestamp(t[:10]) for t in frame.pop("time")])
    frame = frame[["open", "close", "volume"]].astype(float).sort_index()
    return frame[(frame["open"] > 0) & (frame["close"] > 0)]


def parse_minutes(body: dict) -> pd.DataFrame:
    if body.get("status") != "success":
        raise PriceError(f"Upstox answered: {body.get('errors') or body.get('status')}")
    frame = pd.DataFrame(body["data"]["candles"], columns=COLUMNS)
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame.pop("time"))) if len(frame) else pd.DatetimeIndex([], tz=IST)
    return frame[["open", "close", "volume"]].astype(float).sort_index()


def parse_instruments(raw: bytes) -> dict[str, str]:
    """Trading symbol to instrument key for ordinary NSE shares (funds have ISINs starting INF)."""
    rows = json.loads(gzip.decompress(raw))
    return {r["trading_symbol"]: r["instrument_key"] for r in rows
            if r.get("segment") == "NSE_EQ" and r.get("instrument_type") == "EQ" and str(r.get("isin", "")).startswith("INE")}


class Upstox:
    def __init__(self, session: requests.Session | None = None, sleep=time.sleep):
        self._token = os.environ.get(TOKEN, "").strip()
        if not self._token:
            raise PriceError(f"Set {TOKEN} in the .env file first")
        self._session, self._sleep = session or requests.Session(), sleep

    def instruments(self) -> dict[str, str]:
        response = self._session.get(INSTRUMENTS, timeout=60)
        response.raise_for_status()
        return parse_instruments(response.content)

    def candles(self, key: str, start: date, end: date) -> pd.DataFrame:
        return parse_candles(self._get(f"{API}/{quote(key, safe='')}/days/1/{end}/{start}", key))

    def minutes(self, key: str, day: date) -> pd.DataFrame:
        return parse_minutes(self._get(f"{API}/{quote(key, safe='')}/minutes/1/{day}/{day}", key))

    def actions(self, key: str) -> list[Action]:
        try:
            return parse_upstox(self._get(f"{ACTIONS}/{key.split('|')[1]}/corporate-actions", key))
        except ValueError as exc:
            raise PriceError(f"{key}: corporate actions unreadable: {exc}") from exc

    def _get(self, url: str, key: str) -> dict:
        for attempt in range(4):
            try:
                response = self._session.get(
                    url, timeout=30, headers={"Accept": "application/json", "Authorization": f"Bearer {self._token}"})
            except requests.RequestException as exc:
                problem = type(exc).__name__
            else:
                if response.status_code == 200:
                    return response.json()
                if response.status_code in (401, 403):
                    raise PermissionError("Upstox refused the token. Create a new analytics token and update .env")
                problem = f"HTTP {response.status_code}"
                if response.status_code < 500 and response.status_code != 429:
                    break
            self._sleep(5 * (attempt + 1))
        raise PriceError(f"{key}: {problem}")

    def history(self, keys: list[str], start: date, end: date) -> dict[str, pd.DataFrame]:
        """Every key's bars. Fails if more than 2% can't be read, otherwise those stay missing."""
        # Limits: 500 requests a minute and 2,000 in 30 minutes.
        pause = 0.15 if len(keys) <= 1800 else 1.0
        out, failed = {}, []
        for key in keys:
            try:
                out[key] = self.candles(key, start, end)
            except PriceError as exc:
                failed.append(str(exc))
                if len(failed) > max(0.02 * len(keys), 1):
                    raise PriceError(f"{len(failed)} companies failed, for example {failed[0]}") from exc
            self._sleep(pause)
        if failed:
            print(f"No prices for {len(failed)} of {len(keys)} companies: {failed[:3]}")
        return out


def to_prices(history: dict[str, pd.DataFrame], keys: list[str]) -> Prices:
    empty = pd.Series(dtype=float)
    return Prices(*(pd.DataFrame({k: history[k][field] if k in history else empty for k in keys}) for field in ("open", "close")))

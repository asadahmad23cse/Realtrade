"""
Point-in-time Bitcoin history from free public sources.

Every frame is indexed by `known_at` (UTC): the earliest time the value could
have been used. `as_of` joins rely on that index, so a value can never leak
backwards. Endpoints were ported from Alpha-Forge, without its habit of
returning neutral values when a source fails: here a failure raises.
"""

from __future__ import annotations

import io
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

CACHE = Path("data/research/crypto")
SPOT = "https://api.binance.com"
FUTURES = "https://fapi.binance.com"
ARCHIVE = "https://data.binance.vision/data/futures/um/daily/metrics"
FEAR_GREED = "https://api.alternative.me/fng/"
ETF_FLOWS = "https://www.tftc.io/bitcoin-etf-flows/data.json"  # TFTC tracker; flow data provided by SoSoValue
INTERVAL_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
OI_DELAY = pd.Timedelta(minutes=5)          # Binance publishes the snapshot shortly after its timestamp
FEAR_GREED_DELAY = pd.Timedelta(hours=1)    # index is stamped 00:00 UTC and posted soon after

ETF_DELAY = pd.Timedelta(hours=36)          # a US session's flows are complete by midday UTC the next day


def _session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = "research-client/1.0"
    return session


def _get(session: requests.Session, url: str, params: dict | None = None) -> requests.Response:
    for attempt in range(4):
        try:
            resp = session.get(url, params=params, timeout=20)
            if resp.status_code == 404:
                return resp
            resp.raise_for_status()
            return resp
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(1.5 * (attempt + 1))
    raise AssertionError("unreachable")


def _ms(value) -> int:
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    return int(stamp.timestamp() * 1000)


def klines_to_frame(rows: list[list], now_ms: int) -> pd.DataFrame:
    """Convert Binance rows to OHLCV, dropping any candle that has not closed yet."""
    frame = pd.DataFrame([r[:7] for r in rows], columns=["open_time", "Open", "High", "Low", "Close", "Volume", "close_time"])
    frame = frame[frame["close_time"].astype("int64") < now_ms].drop_duplicates("open_time").sort_values("open_time")
    frame[["Open", "High", "Low", "Close", "Volume"]] = frame[["Open", "High", "Low", "Close", "Volume"]].astype(float)
    frame["open_time"] = pd.to_datetime(frame["open_time"].astype("int64"), unit="ms", utc=True)
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame["close_time"].astype("int64") + 1, unit="ms", utc=True), name="known_at")
    return frame.drop(columns="close_time")


def klines(interval: str, start, end=None, symbol: str = "BTCUSDT") -> pd.DataFrame:
    """Closed candles; `known_at` is the candle's close."""
    step, now = INTERVAL_MS[interval], int(time.time() * 1000)
    cursor, stop = _ms(start), min(_ms(end), now) if end is not None else now
    starts = list(range(cursor, stop, step * 1000))
    session = _session()

    def page(begin: int) -> list:
        return _get(session, f"{SPOT}/api/v3/klines", {
            "symbol": symbol, "interval": interval, "startTime": begin,
            "endTime": min(begin + step * 1000, stop) - 1, "limit": 1000}).json()

    with ThreadPoolExecutor(4) as pool:
        rows = [row for chunk in pool.map(page, starts) for row in chunk]
    if not rows:
        raise RuntimeError(f"Binance returned no {interval} candles")
    return klines_to_frame(rows, now)


def funding(start, symbol: str = "BTCUSDT") -> pd.DataFrame:
    """Settled funding rates; known from the settlement time."""
    session, cursor, rows = _session(), _ms(start), []
    while True:
        page = _get(session, f"{FUTURES}/fapi/v1/fundingRate", {"symbol": symbol, "startTime": cursor, "limit": 1000}).json()
        rows += page
        if len(page) < 1000:
            break
        cursor = int(page[-1]["fundingTime"]) + 1
    if not rows:
        raise RuntimeError("Binance returned no funding history")
    index = pd.DatetimeIndex(pd.to_datetime([int(r["fundingTime"]) for r in rows], unit="ms", utc=True), name="known_at")
    return pd.DataFrame({"funding_rate": [float(r["fundingRate"]) for r in rows]}, index=index).sort_index()


def parse_open_interest(raw: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        frame = pd.read_csv(io.BytesIO(archive.read(archive.namelist()[0])))
    index = pd.DatetimeIndex(pd.to_datetime(frame["create_time"], utc=True) + OI_DELAY, name="known_at")
    return pd.DataFrame({"open_interest": frame["sum_open_interest"].astype(float).to_numpy()}, index=index)


def open_interest(start: date, end: date, symbol: str = "BTCUSDT", workers: int = 8) -> pd.DataFrame:
    """Five-minute open interest from Binance's public archive (starts 2020-09-01). Zero readings are dropped as bad data."""
    session = _session()
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]

    def one(day: date) -> pd.DataFrame | None:
        resp = _get(session, f"{ARCHIVE}/{symbol}/{symbol}-metrics-{day:%Y-%m-%d}.zip")
        return None if resp.status_code == 404 else parse_open_interest(resp.content)

    with ThreadPoolExecutor(workers) as pool:
        frames = [f for f in pool.map(one, days) if f is not None]
    if not frames:
        raise RuntimeError("Binance archive returned no open interest")
    out = pd.concat(frames).sort_index()
    out = out[~out.index.duplicated(keep="last")]
    return out[out["open_interest"] > 0]


def fear_greed() -> pd.DataFrame:
    """Daily Fear & Greed index since February 2018."""
    rows = _get(_session(), FEAR_GREED, {"limit": 0}).json()["data"]
    index = pd.DatetimeIndex(pd.to_datetime([int(r["timestamp"]) for r in rows], unit="s", utc=True) + FEAR_GREED_DELAY, name="known_at")
    return pd.DataFrame({"fear_greed": [float(r["value"]) for r in rows]}, index=index).sort_index()


def parse_etf_flows(payload: dict) -> pd.DataFrame:
    days = payload["days"]
    index = pd.DatetimeIndex(pd.to_datetime([d["date"] for d in days], utc=True) + ETF_DELAY, name="known_at")
    return pd.DataFrame({"etf_flow_usd": [float(d["netFlowUsd"]) for d in days]}, index=index).sort_index()


def etf_flows() -> pd.DataFrame:
    """
    Daily net flow into US spot Bitcoin ETFs since January 2024.

    The source may revise figures, so this is the corrected history and not
    exactly what was visible on the day. Keep it local: the underlying data is SoSoValue's.
    """
    return parse_etf_flows(_get(_session(), ETF_FLOWS).json())


def cached(name: str, build, cache: Path = CACHE) -> pd.DataFrame:
    """Load `name` from disk, or build and store it."""
    path = cache / f"{name}.csv.gz"
    if not path.exists():
        cache.mkdir(parents=True, exist_ok=True)
        frame, temp = build(), path.with_suffix(".tmp")
        frame.to_csv(temp, compression="gzip")
        temp.replace(path)
    frame = pd.read_csv(path, index_col="known_at")
    frame.index = pd.to_datetime(frame.index, utc=True, format="ISO8601")
    return frame


def as_of(times: pd.DatetimeIndex, frame: pd.DataFrame, max_age: str | pd.Timedelta) -> pd.DataFrame:
    """Latest row of `frame` known at each time. Values older than `max_age` become NaN, never a neutral default."""
    left = pd.DataFrame(index=times.rename("known_at")).reset_index()
    left["known_at"] = left["known_at"].astype("datetime64[ns, UTC]")
    right = frame.sort_index().reset_index()
    right["known_at"] = right["known_at"].astype("datetime64[ns, UTC]")
    out = pd.merge_asof(left, right, on="known_at", tolerance=pd.Timedelta(max_age))
    return out.set_index("known_at")

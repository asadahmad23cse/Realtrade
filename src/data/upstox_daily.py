"""
Daily prices of many NSE shares from Upstox, read-only, and a private store for them.

Each session is read twice: in the evening with the quote service (a few requests), and one session later with the
candle service. The first reading of each is kept, so a later correction shows up instead of replacing the old price.

It can only send GET requests to the addresses in READ, never follows a redirect, and needs the read-only Analytics
Token. Upstox allows private storage and paper trading but no sharing, so the store stays out of Git and away from Claude.
"""

from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

from src.experiment.upstox_prices import API, INSTRUMENTS, PriceError, Upstox
from src.risk.india_charges import IST

ROOT = Path(__file__).resolve().parents[2]
STORE = ROOT / "data/upstox_daily.db"
QUOTES = "https://api.upstox.com/v3/market-quote/quotes"
READ = ("/v3/market-quote/quotes", "/v3/historical-candle/")
AT_ONCE = 200       # Upstox allows 500, but so many keys make a very long address
MOST_FAILED = 0.02  # a reading with more failures than this stops, so a broken service isn't asked for an hour
EVENING, LATER, YAHOO = "evening", "later", "yahoo"


@dataclass(frozen=True)
class Bar:
    open: float
    high: float
    low: float
    close: float
    volume: float
    estimated: bool = False

    def sound(self) -> bool:
        prices = (self.open, self.high, self.low, self.close)
        return all(math.isfinite(p) and p > 0 for p in prices) and self.low <= min(prices) and self.high >= max(prices) and math.isfinite(self.volume) and self.volume >= 0


class ReadOnly:
    """Lets GET requests to Upstox's price addresses through, and nothing else."""

    def __init__(self, session: requests.Session | None = None):
        self._session = session or requests.Session()

    def get(self, url: str, **options):
        parts = urlsplit(url)
        prices = parts.scheme == "https" and parts.netloc == "api.upstox.com" and parts.path.startswith(READ)
        if not prices and url != INSTRUMENTS:
            raise PermissionError(f"Blocked: {parts.netloc}{parts.path} isn't a price address")
        return self._session.get(url, **{**options, "allow_redirects": False})


def number(value) -> float:
    """A price from an answer. Anything else becomes NaN, which `sound` refuses. True and False are no numbers."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else math.nan


def read_quotes(body: dict, day: date) -> dict[str, Bar]:
    """Instrument key to bar, only for shares whose quote belongs to this session and makes sense."""
    if not isinstance(body, dict) or body.get("status") != "success" or not isinstance(body.get("data"), dict):
        raise PriceError("Upstox's quotes have an unknown form")
    out = {}
    for row in body["data"].values():
        try:
            bar, began = row["ohlc"], datetime.fromtimestamp(row["ohlc"]["ts"] / 1000, IST).date()
            found = Bar(*(number(bar[name]) for name in ("open", "high", "low", "close")), number(row["volume"]))
            key = row["instrument_token"]
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            continue  # it counts as missing
        if began == day and found.sound():
            out[key] = found
    return out


def read_candles(body: dict) -> dict[date, Bar]:
    if not isinstance(body, dict) or body.get("status") != "success":
        raise PriceError("Upstox's candles have an unknown form")
    out = {}
    try:
        for stamp, *values in body["data"]["candles"]:
            bar = Bar(*(number(v) for v in values[:5]))
            if bar.sound():
                out[date.fromisoformat(stamp[:10])] = bar
    except (KeyError, TypeError, ValueError) as error:
        raise PriceError(f"Upstox's candles have an unknown form ({type(error).__name__})") from None
    return out


class Reader:
    def __init__(self, api: Upstox | None = None):
        self.api = api or Upstox(ReadOnly())

    def _get(self, url: str, name: str) -> dict:
        try:
            return self.api._get(url, name)
        except (ValueError, requests.RequestException) as error:  # an answer that isn't JSON
            raise PriceError(f"{name}: unreadable answer ({type(error).__name__})") from None

    def keys(self, symbols: list[str]) -> dict[str, str]:
        """Symbol to instrument key, from Upstox's public list. Shares it doesn't list as ordinary ones are left out."""
        try:
            listed = self.api.instruments()
        except (ValueError, KeyError, OSError, EOFError) as error:  # requests' errors are OSErrors
            raise PriceError(f"Upstox's list of shares: {type(error).__name__}") from None
        return {s: listed[s] for s in symbols if s in listed}

    def evening(self, keys: dict[str, str], day: date) -> dict[str, Bar]:
        names, out = {key: symbol for symbol, key in keys.items()}, {}
        wanted = list(names)
        for start in range(0, len(wanted), AT_ONCE):
            part = wanted[start:start + AT_ONCE]
            found = read_quotes(self._get(f"{QUOTES}?instrument_key={quote(','.join(part), safe=',')}", "quotes"), day)
            out |= {names[key]: bar for key, bar in found.items() if key in names}
        return out

    def later(self, keys: dict[str, str], first: date, last: date) -> dict[str, dict[date, Bar]]:
        out, failed = {}, []
        for symbol, key in keys.items():
            try:
                out[symbol] = read_candles(self._get(f"{API}/{quote(key, safe='')}/days/1/{last}/{first}", symbol))
            except PriceError as error:
                failed.append(str(error))
                if len(failed) > max(MOST_FAILED * len(keys), 1):
                    raise PriceError(f"{len(failed)} shares failed, for example {failed[-1]}") from None
            self.api._sleep(0.15)  # 500 requests a minute are allowed
        return out


class Store:
    """The first price each source gave for a share and day. Nothing is ever changed or deleted here."""

    def __init__(self, path: Path = STORE):
        self.path = Path(path)

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS bars (day TEXT, source TEXT, symbol TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, estimated INTEGER, at TEXT, PRIMARY KEY (day, source, symbol)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS readings (day TEXT, source TEXT, asked TEXT, at TEXT, PRIMARY KEY (day, source)) WITHOUT ROWID;
        """)
        return db

    def save(self, day: date, source: str, asked: list[str], bars: dict[str, Bar], now: datetime) -> None:
        """All or nothing. `asked` is kept too: a share without a price must count as missing, not vanish."""
        with closing(self._open()) as db, db:
            at = now.isoformat(timespec="seconds")
            db.execute("INSERT OR IGNORE INTO readings VALUES (?,?,?,?)", (day.isoformat(), source, json.dumps(sorted(asked)), at))
            db.executemany("INSERT OR IGNORE INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)",
                           [(day.isoformat(), source, s, b.open, b.high, b.low, b.close, b.volume, int(b.estimated), at) for s, b in bars.items()])

    def readings(self, source: str) -> dict[date, list[str]]:
        """Day to the shares that were asked for."""
        if not self.path.exists():
            return {}
        with closing(self._open()) as db:
            return {date.fromisoformat(day): json.loads(asked) for day, asked in db.execute("SELECT day, asked FROM readings WHERE source = ? ORDER BY day", (source,))}

    def bars(self, day: date, source: str) -> dict[str, Bar]:
        if not self.path.exists():
            return {}
        with closing(self._open()) as db:
            rows = db.execute("SELECT symbol, open, high, low, close, volume, estimated FROM bars WHERE day = ? AND source = ?", (day.isoformat(), source)).fetchall()
        return {symbol: Bar(*values, bool(estimated)) for symbol, *values, estimated in rows}

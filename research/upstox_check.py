"""
Check what Upstox really returns, on a handful of shares, before the experiment is registered.

    python research/upstox_check.py              show what would be requested; connects to nothing
    python research/upstox_check.py --connect    run it with the read-only Analytics Token in .env

It only reads. It can't place orders, and never opens the experiment's journal. The saved summary
holds counts, dates and pass or fail: no prices, and never the token.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, time as time_of_day, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.experiment import corporate_actions, results_drift as drift
from src.experiment.nse_calendar import CALENDAR
from src.experiment.results_drift import DESIGN
from src.experiment.upstox_prices import INSTRUMENTS, MARKET_INDEX, PriceError, Upstox, to_prices
from src.risk.india_charges import IST

OUT = ROOT / "data" / "validation" / "upstox_check.json"
# Large, recently split or bonus, less traded, and three whose daily candle was reported a session late in December 2026.
SAMPLE = ["RELIANCE", "HDFCBANK", "TCS", "CDSL", "KSB", "BHARTIARTL", "ETERNAL", "BHEL"]
OLD_MINUTES = date(2022, 1, 31)  # minute history is documented from January 2022
PLAN = [
    ("time of day", "Run between 08:00 and 09:10 on a trading day, when the real daily command runs"),
    ("shares", "The public list of NSE shares contains the sample"),
    ("daily candles", "400 days per share: complete, no missing NSE sessions, yesterday included"),
    ("corporate actions", "Every dividend, bonus and split is readable"),
    ("split handling", "For each bonus or split since 2022: are prices already adjusted, or raw?"),
    ("minute candles", "Latest session, a year ago and January 2022: times, gaps and agreement with the daily close"),
    ("index minutes", "Nifty 500 minutes exist for the same-day comparison"),
    ("holidays", "Upstox's NSE holidays match src/experiment/nse_holidays.json"),
    ("publication times", "What the news service offers, and why it can't replace the exchange's time"),
]


class ReadOnlySession:
    """Allows GET requests to Upstox's data addresses and nothing else."""
    FEEDS = ("/v3/historical-candle/", "/v2/fundamentals/", "/v2/market/holidays", "/v2/news")

    def __init__(self, session: requests.Session | None = None):
        self._session, self.requests, self.seconds = session or requests.Session(), 0, 0.0

    def get(self, url: str, **options):
        parts = urlsplit(url)
        api = parts.scheme == "https" and parts.netloc == "api.upstox.com" and parts.path.startswith(self.FEEDS)
        if not api and url != INSTRUMENTS:
            raise PermissionError(f"Blocked: {parts.netloc}{parts.path} is not a data address")
        started = time.monotonic()
        response = self._session.get(url, allow_redirects=False, **options)
        self.requests, self.seconds = self.requests + 1, self.seconds + time.monotonic() - started
        return response


def last_session(day: date) -> date:
    while not CALENDAR.is_session(day):
        day -= timedelta(days=1)
    return day


def check_time(now: datetime) -> tuple[str, str]:
    """Yesterday's candle arriving by evening proves nothing about the morning, when the experiment needs it."""
    local = now.astimezone(IST)
    if CALENDAR.is_session(local.date()) and time_of_day(8) <= local.time() <= time_of_day(9, 10):
        return "pass", f"Run at {local:%H:%M} on a trading day"
    return "review", f"Run at {local:%a %H:%M}. Repeat between 08:00 and 09:10 on a trading day to see whether yesterday's prices arrive in time"


def check_daily(api, keys: dict[str, str], today: date) -> tuple[str, str]:
    history = {key: api.candles(key, today - timedelta(days=400), today - timedelta(days=1)) for key in keys.values()}
    prices = to_prices(history, list(keys.values()))
    prices.check_calendar()
    expected, problems = last_session(today - timedelta(days=1)), []
    for name, key in keys.items():
        bars = history[key]
        if bars.empty or bars.index[-1].date() != expected:
            problems.append(f"{name} ends {bars.index[-1].date() if len(bars) else 'nowhere'}, expected {expected}")
        elif prices.close[key].isna().any() or not (bars[["open", "close"]] > 0).all().all():
            problems.append(f"{name} has missing or zero prices")
    if len(prices.close) <= DESIGN["momentum_sessions"][0]:
        problems.append(f"only {len(prices.close)} sessions, {DESIGN['momentum_sessions'][0] + 1} needed")
    return ("fail", "; ".join(problems)) if problems else ("pass", f"{len(prices.close)} sessions, up to {expected}")


def check_splits(api, keys: dict[str, str], actions: dict[str, list], today: date) -> tuple[str, str]:
    """A split on the record shows whether Upstox's history is adjusted. The experiment handles both, but not a mixture."""
    found = []
    for name, key in keys.items():
        for action in actions.get(name, []):
            if action.kind != "shares" or not OLD_MINUTES <= action.ex_date < today:
                continue
            bars = api.candles(key, action.ex_date - timedelta(days=10), min(action.ex_date + timedelta(days=10), today - timedelta(days=1)))
            before, after = bars[bars.index.date < action.ex_date], bars[bars.index.date >= action.ex_date]
            factor = None
            if len(before) and len(after):
                factor = corporate_actions.share_factor([action], before["close"].iloc[-1], after["open"].iloc[0])
            kind = "unclear" if factor is None else "adjusted" if factor == 1 else "raw"
            found.append((f"{name} {action.ex_date}: {kind}", kind))
    kinds, text = {kind for _, kind in found}, "; ".join(line for line, _ in found)
    if not found:
        return "review", "No split or bonus in the sample. Repeat with --symbols and a share that had one"
    return ("pass", text) if len(kinds) == 1 and "unclear" not in kinds else ("review", text)


def check_minutes(api, keys: dict[str, str], today: date) -> tuple[str, str]:
    """Judged by the same rules the experiment uses, so a pass here means the same-day variants can work."""
    day, notes, problems = last_session(today - timedelta(days=1)), [], []
    for name, key in keys.items():
        bars, daily = api.minutes(key, day), api.candles(key, day, day)["close"]
        status, usable = drift.session_minutes(bars, day, float(daily.iloc[-1]) if len(daily) else float("nan"))
        if status != "ok":
            problems.append(f"{name}: {status}, {len(bars)} bars" + (f" ending {bars.index[-1]:%H:%M}" if len(bars) else ""))
            continue
        apart = abs(usable["close"].iloc[-1] / daily.iloc[-1] - 1)
        extra = len(bars) - len(usable)
        notes.append(f"{name} {len(usable)} bars, {extra} outside 09:15-15:30 or without trades, {apart:.2%} from daily close")
    name, key = next(iter(keys.items()))
    for day in (today - timedelta(days=365), OLD_MINUTES):
        tried = [day - timedelta(days=back) for back in range(5)]
        if not any(len(api.minutes(key, d)) for d in tried):
            problems.append(f"{name}: no minutes near {day}")
    return ("fail", "; ".join(problems)) if problems else ("pass", "; ".join(notes))


def check_index(api, today: date) -> tuple[str, str]:
    day = last_session(today - timedelta(days=1))
    bars = api.minutes(MARKET_INDEX, day)
    status, _ = drift.session_minutes(bars, day)
    return ("pass" if status == "ok" else "fail"), f"{status}: {len(bars)} minutes on {day}"


def check_holidays(body: dict, year: int) -> tuple[str, str]:
    theirs = {row["date"] for row in body["data"] if "NSE" in (row.get("closed_exchanges") or [])
              and row["date"].startswith(str(year)) and row.get("holiday_type") != "SETTLEMENT_HOLIDAY"
              and date.fromisoformat(row["date"]).weekday() < 5}
    special = {row["date"] for row in body["data"] if row["date"].startswith(str(year)) and row.get("holiday_type") == "SPECIAL_TIMING"}
    ours = set(CALENDAR.years[str(year)]["closed"])
    if theirs == ours and not special:
        return "pass", f"{len(ours)} weekday holidays match"
    return "review", f"only Upstox: {sorted(theirs - ours)}; only ours: {sorted(ours - theirs)}; special hours: {sorted(special)}"


def check_news(body: dict) -> tuple[str, str]:
    times = [item["published_time"] for items in body["data"].values() for item in items]
    first = datetime.fromtimestamp(min(times) / 1000, IST).date() if times else "none"
    return "manual", (f"{len(times)} articles from the last week, oldest {first}. These are article times, not exchange times. "
                      "For three recent results, compare the time shown on the exchange's own notice by hand")


def run(api, get, symbols: list[str], now: datetime) -> dict[str, dict]:
    """
    api: an Upstox reader. get(url): one more read-only request, as JSON.
    A failed check never stops the others, except that a refused token stops everything.
    """
    today, results, keys, actions = now.astimezone(IST).date(), {}, {}, {}

    def record(name: str, check) -> None:
        try:
            status, detail = check()
        except PermissionError:
            raise
        except Exception as exc:  # whatever Upstox sends, the remaining checks still have to run
            status, detail = "fail", f"{type(exc).__name__}: {exc}"[:300]
        results[name] = {"status": status, "detail": detail}

    def shares():
        listed = api.instruments()
        keys.update({s: listed[s] for s in symbols if s in listed})
        missing = [s for s in symbols if s not in listed]
        return ("fail", f"not listed: {missing}") if missing else ("pass", f"{len(listed)} shares listed")

    def corporate():
        actions.update({name: api.actions(key) for name, key in keys.items()})
        kinds = [a.kind for found in actions.values() for a in found]
        unknown = [f"{name} {a.ex_date} {a.text}" for name, found in actions.items() for a in found if a.kind == "other"]
        text = f"{kinds.count('dividend')} dividends, {kinds.count('shares')} splits or bonuses; a person must check: {unknown}"
        return ("review" if unknown or not kinds else "pass"), text

    record("time of day", lambda: check_time(now))
    record("shares", shares)
    if not keys:
        return results
    record("daily candles", lambda: check_daily(api, keys, today))
    record("corporate actions", corporate)
    record("split handling", lambda: check_splits(api, keys, actions, today))
    record("minute candles", lambda: check_minutes(api, keys, today))
    record("index minutes", lambda: check_index(api, today))
    record("holidays", lambda: check_holidays(get("https://api.upstox.com/v2/market/holidays"), today.year))
    news = "https://api.upstox.com/v2/news?category=instrument_keys&instrument_keys=" + quote(",".join(keys.values()), safe=",")
    record("publication times", lambda: check_news(get(news)))
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--connect", action="store_true", help="really contact Upstox")
    parser.add_argument("--symbols", nargs="+", default=SAMPLE)
    args = parser.parse_args()
    symbols = [s.upper() for s in args.symbols]
    if len(symbols) > 10:
        parser.error("Use at most 10 shares: this is a small check")
    if not args.connect:
        print(f"Nothing was contacted. With --connect, these read-only checks run on {', '.join(symbols)}:\n")
        print("\n".join(f"  {name:18} {text}" for name, text in PLAN))
        return
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    session, now = ReadOnlySession(), datetime.now(IST)
    api = Upstox(session)
    results = run(api, lambda url: api._get(url, "upstox"), symbols, now)
    pace = session.seconds / max(session.requests, 1)
    summary = {"checked_at": now.isoformat(timespec="seconds"), "symbols": symbols, "requests": session.requests,
               "seconds_per_request": round(pace, 2), "results": results}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    for name, row in results.items():
        print(f"{row['status'].upper():7} {name}: {row['detail']}")
    print(f"\n{session.requests} requests, {pace:.2f} s each. 500 companies would take about {500 * (pace + 0.15) / 60:.0f} minutes. Saved to {OUT.relative_to(ROOT)}")
    if any(row["status"] == "fail" for row in results.values()):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (PriceError, PermissionError, OSError) as error:
        sys.exit(f"Stopped: {error}")

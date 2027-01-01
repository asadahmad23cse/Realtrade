"""
Daily commands for the quarterly-results paper experiment. Nothing here can place an order.

    python research/results_drift.py register                    once, before the first event
    python research/results_drift.py universe 2026-12-31         once per season, before results start
    python research/results_drift.py events results.csv          evening: add new announcements
    python research/results_drift.py scores scores.json          evening: lock Claude's scores (arm E)
    python research/results_drift.py picks picks.json            evening: lock Claude's own picks (arm F)
    python research/results_drift.py daily                       08:00 on trading days, before 09:15
    python research/results_drift.py resolve EVENT FACTOR EX_DATE SOURCE  correct a split or bonus
    python research/results_drift.py report

Guide: docs/research/2027-01-results-drift-guide.md
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd

from src.experiment import results_drift as drift
from src.experiment.journal import Journal, JournalError
from src.experiment.results_drift import DESIGN
from src.experiment.upstox_prices import Upstox, to_prices
from src.risk.india_charges import IST

JOURNAL = ROOT / "data/experiment/results_drift.db"
HEADS = ROOT / "research_log/results_drift_heads.txt"


def registration(journal: Journal) -> dict:
    found = journal.read("registration").get("design")
    if found is None:
        raise JournalError("The experiment isn't registered yet: run `register` first")
    if found["design"] != DESIGN:
        raise JournalError("The rules changed after registration. Restore them, or start a new journal")
    return found


def register(journal: Journal, now: datetime, commit: str) -> bool:
    return journal.add("registration", "design", {"design": DESIGN, "commit": commit}, now)


def check_history(journal: Journal, heads: Path) -> tuple[int, str]:
    """Verify the chain and that every hash saved earlier is still part of it."""
    count, head = journal.verify()
    saved = [line.split()[-1] for line in heads.read_text().splitlines() if line.strip()] if heads.exists() else []
    for value in saved:
        if not journal.contains_hash(value):
            raise JournalError("The journal no longer contains a hash saved earlier: entries were removed or replaced")
    return count, head


def save_head(journal: Journal, heads: Path, now: datetime) -> None:
    count, head = check_history(journal, heads)
    if heads.exists() and heads.read_text().strip().endswith(head):
        return
    heads.parent.mkdir(parents=True, exist_ok=True)
    with heads.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{now.astimezone(timezone.utc).isoformat(timespec='seconds')} {count} {head}\n")


def quarter_end(text: str) -> str:
    day = date.fromisoformat(text)
    if (day + timedelta(days=1)).day != 1 or day.month % 3:
        raise ValueError(f"{text} is not a quarter end such as 2026-12-31")
    return day.isoformat()


def add_universe(journal: Journal, period: str, instruments: dict[str, str], history: dict, now: datetime) -> int:
    """Fix the season's 500 most traded companies and the 30 that count as covered."""
    registration(journal)
    if now.astimezone(IST).date() <= date.fromisoformat(quarter_end(period)):
        raise ValueError("Fix the universe after the quarter ends")
    size, span = DESIGN["universe_size"], DESIGN["turnover_sessions"]
    prices = to_prices(history, list(instruments.values()))
    recent = prices.close.index[-span:]
    if len(recent) < span:
        raise ValueError(f"Only {len(recent)} sessions of prices; {span} are needed")
    rows = []
    for symbol, key in instruments.items():
        if key in history:
            bars = history[key].reindex(recent)
            if bars["close"].notna().sum() >= 0.8 * span:
                full = bool(prices.close[key].iloc[-DESIGN["momentum_sessions"][0] - 1:].notna().all())
                rows.append((float((bars["close"] * bars["volume"]).sum() / span), symbol, key, full))
    rows = sorted(rows, reverse=True)[:size]
    if len(rows) < size:
        raise ValueError(f"Only {len(rows)} companies have enough history; {size} are needed")
    covered = {symbol for _, symbol, _, full in [r for r in rows if r[3]][:DESIGN["covered_companies"]]}
    companies = {symbol: {"key": key, "rank": rank, "covered": symbol in covered}
                 for rank, (_, symbol, key, _) in enumerate(rows, 1)}
    journal.add("universe", period, {"as_of": recent[-1].date().isoformat(), "companies": companies}, now)
    return len(companies)


def add_events(journal: Journal, rows: list[dict], now: datetime) -> dict[str, str]:
    """Record announcements. Returns the reason for every row that was not accepted."""
    registration(journal)
    universes, known, refused = journal.read("universe"), journal.read("event"), {}
    for number, row in enumerate(rows, 2):
        name = f"line {number} ({row.get('symbol', '?')})"
        try:
            symbol, period = row["symbol"].strip().upper(), quarter_end(row["period"].strip())
            published = datetime.fromisoformat(row["published_at"].strip())
            source, link = row["source"].strip(), (row.get("link") or "").strip()
        except (KeyError, ValueError, AttributeError, TypeError) as exc:
            refused[name] = f"unreadable: {exc}"
            continue
        key = drift.event_id(period, symbol)
        if published.tzinfo is None:
            refused[name] = "publication time has no time zone (use +05:30)"
        elif published.astimezone(IST).strftime("%H:%M:%S") == "00:00:00":
            refused[name] = "only a date was given; the exact publication time is needed"
        elif published > now:
            refused[name] = "publication time is in the future"
        elif not source:
            refused[name] = "no source"
        elif period not in universes:
            refused[name] = f"no universe fixed for {period}"
        elif symbol not in universes[period]["companies"]:
            refused[name] = "not one of this season's companies"
        elif published < universes[period]["_at"]:
            refused[name] = "published before the universe was fixed"
        elif key in known:
            if datetime.fromisoformat(known[key]["published_at"]) != published:
                refused[name] = "already recorded with another time; the first record stands"
        else:
            payload = {"symbol": symbol, "period": period, "published_at": published.isoformat(), "source": source, "link": link}
            journal.add("event", key, payload, now)
            known[key] = payload
    return refused


def add_scores(journal: Journal, rows: list[dict], now: datetime) -> dict[str, str]:
    """Lock Claude's 1-5 scores. An incomplete score, or one using later evidence, is refused."""
    registration(journal)
    events, locked, refused = journal.read("event"), journal.read("score"), {}
    for row in rows:
        key = str(row.get("event_id", "?"))
        try:
            if key not in events:
                raise ValueError("unknown event")
            if key in locked:
                raise ValueError("already scored; the first score stands")
            if type(row["score"]) is not int or not 1 <= row["score"] <= 5:
                raise ValueError("score must be a whole number from 1 to 5")
            if not row["evidence"]:
                raise ValueError("no evidence given")
            for item in row["evidence"]:
                if not item["text"].strip() or not item["source"].strip():
                    raise ValueError("evidence needs text and a source")
                when = datetime.fromisoformat(item["published_at"])
                if when.tzinfo is None or when > now:
                    raise ValueError("evidence needs a past publication time with a time zone")
            for field in ("invalidation", "model", "prompt_version"):
                if not str(row[field]).strip():
                    raise ValueError(f"{field} is empty")
            payload = {f: row[f] for f in ("score", "evidence", "contradicting", "missing", "invalidation", "model", "prompt_version")}
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            refused[key] = f"missing {exc}" if isinstance(exc, KeyError) else str(exc)
            continue
        journal.add("score", key, payload, now)
        locked[key] = payload
    return refused


def add_picks(journal: Journal, rows: list[dict], now: datetime) -> dict[str, str]:
    registration(journal)
    events, refused = journal.read("event"), {}
    for row in rows:
        key = str(row.get("event_id", "?"))
        if key not in events or not str(row.get("reason", "")).strip() or not str(row.get("model", "")).strip():
            refused[key] = "needs a known event_id, a reason and a model"
        else:
            try:
                journal.add("pick", key, {"reason": row["reason"], "model": row["model"]}, now)
            except JournalError as exc:
                refused[key] = str(exc)
    return refused


def waiting(journal: Journal) -> tuple[dict, dict]:
    """Events without a decision, and on-time decisions without an outcome."""
    decisions, outcomes = journal.read("decision"), journal.read("outcome")
    return ({k: e for k, e in journal.read("event").items() if k not in decisions},
            {k: d for k, d in decisions.items() if d["status"] == "ok" and k not in outcomes})


def daily(journal: Journal, fetch, clock) -> dict[str, int]:
    """
    Lock decisions for finished sessions and record outcomes for finished trades.

    fetch(keys) must return Prices for the season's companies. clock() gives the current time and is
    read at each write, because fetching takes minutes and a decision after the open must count as late.
    """
    registration(journal)
    undecided, unsettled = waiting(journal)
    counts = {"decided": 0, "strong": 0, "late": 0, "no_price": 0, "settled": 0, "needs_review": 0}
    universes = journal.read("universe")
    for season in sorted({e["period"] for e in undecided.values()} | {d["season"] for d in unsettled.values()}):
        universe = universes[season]
        prices = fetch([c["key"] for c in universe["companies"].values()])
        bar = drift.threshold(season, journal.read("decision"))
        for key, event in undecided.items():
            if event["period"] != season:
                continue
            now = clock()
            decision = drift.decide(key, event, universe, prices, bar, now)
            if decision:
                journal.add("decision", key, decision, now)
                counts["decided"] += decision["status"] == "ok"
                counts["strong"] += decision.get("strong", False)
                counts["late"] += decision["status"] == "late"
                counts["no_price"] += decision["status"] == "no_price"
        for key, decision in unsettled.items():
            if decision["season"] != season:
                continue
            outcome = drift.settle(decision, universe["companies"][decision["symbol"]]["key"], prices)
            if outcome:
                journal.add("outcome", key, outcome, clock())
                counts["settled"] += 1
                counts["needs_review"] += "review" in (outcome["normal"]["status"], outcome["delayed"]["status"])
    return counts


def resolved_outcomes(journal: Journal) -> dict[str, dict]:
    """Outcomes with each confirmed split or bonus applied."""
    outcomes = journal.read("outcome")
    for key, fix in journal.read("correction").items():
        for leg in ("normal", "delayed"):
            item = outcomes[key][leg]
            if item["status"] == "review":
                factor = fix["factor"] if item["entry_session"] < fix["ex_date"] <= item["exit_session"] else 1.0
                outcomes[key][leg] = {**item, "status": "ok", "gross": item["exit"] * factor / item["entry"] - 1}
    return outcomes


def resolve(journal: Journal, key: str, factor: float, ex_date: str, source: str, now: datetime) -> None:
    """factor: shares held after the action for each share before (2 for a 1:1 bonus, 1 for a genuine price move)."""
    registration(journal)
    outcome = journal.read("outcome").get(key)
    if outcome is None or "review" not in (outcome["normal"]["status"], outcome["delayed"]["status"]):
        raise ValueError(f"{key} has nothing to review")
    if not 0 < factor <= 100 or not source.strip():
        raise ValueError("Give a positive factor and the source that confirms it")
    journal.add("correction", key, {"factor": factor, "ex_date": date.fromisoformat(ex_date).isoformat(), "source": source}, now)


def report(journal: Journal, now: datetime) -> dict:
    """
    Progress, without results until a registered decision point.

    Looking at returns early tempts anyone to stop or change rules at a lucky moment.
    """
    seed = registration(journal)["_at"].isoformat()
    undecided, unsettled = waiting(journal)
    decisions, outcomes = journal.read("decision"), resolved_outcomes(journal)
    scores, seasons, complete = journal.read("score"), {}, []
    for season in sorted(journal.read("universe")):
        mine = {k: d for k, d in decisions.items() if d["season"] == season}
        review = [k for k in mine if k in outcomes and "review" in (outcomes[k]["normal"]["status"], outcomes[k]["delayed"]["status"])]
        pending = sum(k.startswith(season) for k in undecided) + sum(k.startswith(season) for k in unsettled)
        seasons[season] = {
            "events": sum(k.startswith(season) for k in journal.read("event")),
            "strong": sum(d.get("strong", False) for d in mine.values()),
            "late": sum(d["status"] == "late" for d in mine.values()),
            "no_price": sum(d["status"] == "no_price" for d in mine.values()),
            "scored": sum(k in scores for k in mine), "waiting": pending, "needs_review": review}
        over = now.astimezone(IST).date() > date.fromisoformat(season) + timedelta(days=DESIGN["season_open_days"])
        if over and mine and not pending and not review and len(complete) == len(seasons) - 1:
            complete.append(season)
    out = {"seasons": seasons, "complete": len(complete), "result": None}
    points = [n for n in (DESIGN["futility_seasons"], *DESIGN["decision_seasons"]) if n <= len(complete)]
    if points:
        used = complete[:points[-1]]
        frame = drift.assemble({k: d for k, d in decisions.items() if d["season"] in used}, outcomes, scores, journal.read("pick"), seed)
        result = drift.verdict(frame, len(used)) if not frame.empty else {"decision": "no events"}
        if len(used) == DESIGN["futility_seasons"]:
            result = {"decision": result["decision"]}
        else:
            result["arms"] = {arm: drift.advantage(frame, frame[arm], confidence=DESIGN["secondary_confidence"])
                              for arm in ("C", "C2", "D", "E", "F", "R")}
            result["claude_skill"] = drift.claude_skill(frame)
        out["result"] = {"seasons_used": used, **result}
    return out


def main() -> None:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("register", "daily", "report"):
        commands.add_parser(name)
    commands.add_parser("universe").add_argument("period")
    for name in ("events", "scores", "picks"):
        commands.add_parser(name).add_argument("file", type=Path)
    fix = commands.add_parser("resolve")
    fix.add_argument("event"), fix.add_argument("factor", type=float), fix.add_argument("ex_date"), fix.add_argument("source")
    args = parser.parse_args()

    def clock() -> datetime:
        return datetime.now(timezone.utc)

    now = clock()
    today = now.astimezone(IST).date()
    journal = Journal(JOURNAL)
    check_history(journal, HEADS)
    out: object = None
    if args.command == "register":
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        out = "registered" if register(journal, now, commit) else "already registered"
    elif args.command == "universe":
        registration(journal)
        api = Upstox()
        instruments = api.instruments()
        history = api.history(list(instruments.values()), today - timedelta(days=400), today - timedelta(days=1))
        out = f"{add_universe(journal, args.period, instruments, history, clock())} companies fixed for {args.period}"
    elif args.command == "events":
        with args.file.open(encoding="utf-8-sig", newline="") as handle:
            out = {"refused": add_events(journal, list(csv.DictReader(handle)), now)}
    elif args.command in ("scores", "picks"):
        rows = json.loads(args.file.read_text(encoding="utf-8"))
        out = {"refused": (add_scores if args.command == "scores" else add_picks)(journal, rows, now)}
    elif args.command == "daily":
        def fetch(keys: list[str]):
            return to_prices(Upstox().history(keys, today - timedelta(days=400), today - timedelta(days=1)), keys)
        out = daily(journal, fetch, clock)
    elif args.command == "resolve":
        resolve(journal, args.event, args.factor, args.ex_date, args.source, now)
        out = "recorded"
    else:
        out = report(journal, now)
    save_head(journal, HEADS, clock())
    print(json.dumps(out, indent=2, ensure_ascii=True) if isinstance(out, dict) else out)


if __name__ == "__main__":
    try:
        main()
    except (JournalError, ValueError, RuntimeError, PermissionError, OSError) as error:
        sys.exit(f"Stopped: {error}")

"""
Daily commands for the quarterly-results paper experiment. Nothing here can place an order.

    python research/results_drift.py register                    once, before the first event
    python research/results_drift.py universe 2026-12-31         once per season, before results start
    python research/results_drift.py events results.csv          evening: add new announcements
    python research/results_drift.py scores scores.json          evening: lock Claude's scores (arm E)
    python research/results_drift.py picks picks.json            evening: lock Claude's own picks (arm F)
    python research/results_drift.py daily                       08:00 on trading days, before 09:15
    python research/results_drift.py resolve EVENT FACTOR EX_DATE SOURCE  confirm a split, bonus or price jump
    python research/results_drift.py amend REASON                record a code correction after registration
    python research/results_drift.py report

Guide: docs/research/2027-01-results-drift-guide.md
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd

from src.experiment import results_drift as drift
from src.experiment.fingerprint import code_fingerprint, rate_rows, versions
from src.experiment.journal import Journal, JournalError
from src.experiment.nse_calendar import CALENDAR
from src.experiment.results_drift import DESIGN
from src.experiment.upstox_prices import MARKET_INDEX, PriceError, Upstox, to_prices
from src.risk.india_charges import IST

JOURNAL = ROOT / "data/experiment/results_drift.db"
HEADS = ROOT / "research_log/results_drift_heads.txt"


def registration(journal: Journal, allow_changed_code: bool = False) -> dict:
    """The registered design. Refuses to continue if the rules, calculations or past tax rates differ from it."""
    found = journal.read("registration").get("design")
    if found is None:
        raise JournalError("The experiment isn't registered yet: run `register` first")
    if found["design"] != DESIGN:
        raise JournalError("The rules changed after registration. Restore them, or start a new journal")
    if rate_rows()[:len(found["rates"])] != found["rates"]:
        raise JournalError("A tax rate that was already registered has changed. Add a new row instead")
    accepted = [found, *journal.read("amendment").values()][-1]["code"]
    current = code_fingerprint()
    if current != accepted and not allow_changed_code:
        changed = sorted(name for name in current if current[name] != accepted.get(name))
        raise JournalError(f"Calculation code changed after registration: {', '.join(changed)}. Restore it, or record why with `amend`")
    return found


def register(journal: Journal, now: datetime, commit: str) -> bool:
    if journal.read("registration"):
        registration(journal)
        return False
    return journal.add("registration", "design", {
        "design": DESIGN, "code": code_fingerprint(), "rates": rate_rows(), "versions": versions(), "commit": commit}, now)


def amend(journal: Journal, reason: str, now: datetime, commit: str) -> None:
    """Accept corrected code. The reason stays in the journal and in every report."""
    registration(journal, allow_changed_code=True)
    if len(reason.strip()) < 10:
        raise ValueError("Explain the correction")
    journal.add("amendment", str(len(journal.read("amendment")) + 1),
                {"reason": reason.strip(), "code": code_fingerprint(), "versions": versions(), "commit": commit}, now)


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
    ended = final_verdict(journal)
    if ended:
        raise ValueError(f"The experiment has ended: {ended['decision']}. No new season can be added")
    if any(other > period for other in journal.read("universe")):
        raise ValueError("A later season is already fixed. Seasons must be added in order")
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
    closed = journal.read("season")
    for number, row in enumerate(rows, 2):
        name = f"line {number} ({row.get('symbol', '?')})"
        try:
            symbol, period = row["symbol"].strip().upper(), quarter_end(row["period"].strip())
            written = row["published_at"].strip()
            published, precision = datetime.fromisoformat(written), drift.time_precision(written)
            source, link = row["source"].strip(), (row.get("link") or "").strip()
            time_source = (row.get("time_source") or "").strip().lower()
        except (KeyError, ValueError, AttributeError, TypeError) as exc:
            refused[name] = f"unreadable: {exc}"
            continue
        key = drift.event_id(period, symbol)
        if published.tzinfo is None:
            refused[name] = "publication time has no time zone (use +05:30)"
        elif precision in ("day", "hour") or published.astimezone(IST).strftime("%H:%M:%S") == "00:00:00":
            refused[name] = "only a date or an hour was given; the exact publication time is needed"
        elif published > now:
            refused[name] = "publication time is in the future"
        elif not source:
            refused[name] = "no source"
        elif period not in universes:
            refused[name] = f"no universe fixed for {period}"
        elif symbol not in universes[period]["companies"]:
            refused[name] = "not one of this season's companies"
        elif period in closed:
            refused[name] = "this season is closed"
        elif published < universes[period]["_at"]:
            refused[name] = "published before the universe was fixed"
        elif key in known:
            if datetime.fromisoformat(known[key]["published_at"]) != published:
                refused[name] = "already recorded with another time; the first record stands"
        else:
            payload = {"symbol": symbol, "period": period, "published_at": published.isoformat(), "source": source, "link": link,
                       "time_source": time_source, "published_text": written, "time_precision": precision}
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


def daily(journal: Journal, source, clock) -> dict[str, int]:
    """
    Lock decisions for finished sessions and record outcomes for finished trades.

    source: prices(keys), actions(key) and minutes(key, day), as in `Live` below.
    clock() gives the current time and is read at each write, because fetching takes minutes and
    a decision after the open must count as late.
    """
    registration(journal)
    undecided, unsettled = waiting(journal)
    counts = dict.fromkeys(("decided", "strong", "late", "no_price", "unclear_action", "settled", "needs_review", "no_actions"), 0)
    content = json.dumps(CALENDAR.years, sort_keys=True)
    journal.add("calendar", hashlib.sha256(content.encode()).hexdigest(), {"years": CALENDAR.years}, clock())
    universes, index_minutes = journal.read("universe"), {}

    def minutes(key: str, day: date):
        try:
            return source.minutes(key, day)
        except PriceError:
            return None  # only the secondary same-day variant needs these

    for season in sorted({e["period"] for e in undecided.values()} | {d["season"] for d in unsettled.values()}):
        universe = universes[season]
        prices = source.prices([c["key"] for c in universe["companies"].values()])
        prices.check_calendar()
        past = journal.read("decision")
        bars = {field: drift.threshold(season, past, field) for field in ("reaction", "reaction_same_day", "reaction_after_minute")}
        for key, event in undecided.items():
            if event["period"] != season or not drift.decision_due(event, prices, clock()):
                continue
            instrument = universe["companies"][event["symbol"]]["key"]
            now = clock()
            decision = drift.decide(event, universe, prices, bars, now)
            if decision["status"] not in ("late", "no_price"):
                own = market = None
                if drift.same_day_moves(event, None, None)["before"] == "no_minutes":  # published in market hours, exact time known
                    day = datetime.fromisoformat(event["published_at"]).astimezone(IST).date()
                    own = minutes(instrument, day)
                    if day not in index_minutes:
                        index_minutes[day] = minutes(MARKET_INDEX, day)
                    market = index_minutes[day]
                try:
                    actions = source.actions(instrument)
                except PriceError:
                    counts["no_actions"] += 1  # tried again next run; after the deadline it is recorded as late
                    continue
                now = clock()
                decision = drift.decide(event, universe, prices, bars, now, actions, own, market)
            journal.add("decision", key, decision, now)
            counts["strong"] += decision.get("strong", False)
            counts["decided" if decision["status"] == "ok" else decision["status"]] += 1
        for key, decision in unsettled.items():
            if decision["season"] != season:
                continue  # seasons overlap, and each has its own companies
            instrument = universe["companies"][decision["symbol"]]["key"]
            if drift.settle(decision, instrument, prices) is None:
                continue
            try:
                outcome = drift.settle(decision, instrument, prices, source.actions(instrument))
            except PriceError:
                counts["no_actions"] += 1
                continue
            journal.add("outcome", key, outcome, clock())
            counts["settled"] += 1
            counts["needs_review"] += needs_review(outcome)
    closed, now = journal.read("season"), clock()
    if any(season_over(season, now) for season in universes if season not in closed):
        review_seasons(journal, now)
    return counts


def needs_review(outcome: dict) -> bool:
    return "review" in (outcome["normal"]["status"], outcome["delayed"]["status"])


def resolved_outcomes(journal: Journal) -> dict[str, dict]:
    """Outcomes with each confirmed split, bonus or price jump applied."""
    outcomes = journal.read("outcome")
    for key, fix in journal.read("correction").items():
        for leg in ("normal", "delayed"):
            item = outcomes[key][leg]
            if item["status"] == "review":
                inside = item["entry_session"] < fix["ex_date"] <= item["exit_session"]
                factor = fix["factor"] if inside else 1.0
                paid = item["dividends"] if fix["dividends"] is None or not inside else fix["dividends"]
                outcomes[key][leg] = {**item, "status": "ok", "gross": (item["exit"] * factor + paid) / item["entry"] - 1,
                                      "price_only": item["exit"] * factor / item["entry"] - 1}
    return outcomes


def resolve(journal: Journal, key: str, factor: float, ex_date: str, source: str, now: datetime,
            dividends: float | None = None) -> None:
    """
    factor: shares held after the action for each share before (2 for a 1:1 bonus, 1 for a genuine price move).
    dividends: rupees received per original share, only if the recorded amount is wrong.
    """
    registration(journal)
    outcome = journal.read("outcome").get(key)
    if outcome is None or not needs_review(outcome):
        raise ValueError(f"{key} has nothing to review")
    if not 0 < factor <= 100 or not source.strip() or (dividends is not None and dividends < 0):
        raise ValueError("Give a positive factor and the source that confirms it")
    journal.add("correction", key, {"factor": factor, "ex_date": date.fromisoformat(ex_date).isoformat(),
                                    "dividends": dividends, "source": source}, now)


def final_verdict(journal: Journal) -> dict | None:
    return next((v for v in journal.read("verdict").values() if drift.is_final(v["decision"])), None)


def review_seasons(journal: Journal, now: datetime) -> tuple[pd.DataFrame, dict]:
    """
    Counts for each season. Records every newly finished season and every decision point reached.

    Once recorded, neither changes: not with later data, corrected code or more seasons.
    """
    seed = registration(journal)["_at"].isoformat()
    undecided, unsettled = waiting(journal)
    decisions, outcomes = journal.read("decision"), resolved_outcomes(journal)
    events, scores, picks, universes = (journal.read(kind) for kind in ("event", "score", "pick", "universe"))
    frame = drift.assemble(decisions, outcomes, scores, picks, seed)
    seasons, closed = {}, journal.read("season")
    earlier_done = True
    for season in sorted(universes):
        mine = {k: d for k, d in decisions.items() if d["season"] == season}
        recorded = sum(e["period"] == season for e in events.values())
        review = [k for k in mine if k in outcomes and needs_review(outcomes[k])]
        pending = sum(e["period"] == season for e in undecided.values()) + sum(d["season"] == season for d in unsettled.values())
        statuses = [d["status"] for d in mine.values()]
        usable = frame[frame["season"] == season] if len(frame) else frame
        seasons[season] = {
            "companies": len(universes[season]["companies"]), "events": recorded, "usable": len(usable),
            "strong": sum(d.get("strong", False) for d in mine.values()),
            **{name: statuses.count(name) for name in ("late", "no_price", "unclear_action")},
            "could_not_buy": sum(k in outcomes and outcomes[k]["normal"]["status"] == "no_entry" for k in mine),
            "scored": sum(k in scores for k in mine), "waiting": pending, "needs_review": review}
        over = season_over(season, now)
        earlier_done = earlier_done and (season in closed or (over and not pending and not review))
        if not earlier_done:
            continue
        if season not in closed:
            short = [line for lines in drift.evidence_problems(usable, 1).values() for line in lines]
            if recorded < DESIGN["minimum_reported_share"] * len(universes[season]["companies"]):
                short.append("too few of the season's companies were recorded")
            if recorded and len(usable) < (1 - DESIGN["maximum_missing_share"]) * recorded:
                short.append("too many recorded events have no usable result")
            journal.add("season", season, {"enough_evidence": not short, "too_little_evidence": short}, now)
            closed[season] = {"enough_evidence": not short, "too_little_evidence": short}
        seasons[season]["too_little_evidence"] = closed[season]["too_little_evidence"]

    known = {key: v["decision"] for key, v in journal.read("verdict").items()}
    if not any(map(drift.is_final, known.values())):
        finished = [(season, closed[season]["enough_evidence"]) for season in sorted(closed)]
        for point in drift.checkpoints(frame, finished, known):
            if point["checkpoint"] in known:
                continue
            if point["checkpoint"] == str(DESIGN["futility_seasons"]):  # no figures this early, not even in the journal
                point = {name: point[name] for name in ("checkpoint", "seasons_used", "decision")}
            journal.add("verdict", point["checkpoint"], point, now)
    return frame, seasons


def season_over(season: str, now: datetime) -> bool:
    return now.astimezone(IST).date() > date.fromisoformat(season) + timedelta(days=DESIGN["season_open_days"])


def report(journal: Journal, now: datetime) -> dict:
    """
    Progress, without results until a registered decision point.

    Looking at returns early tempts anyone to stop or change rules at a lucky moment. A finished season
    with too little evidence doesn't count towards the decision points; that is judged from counts only.
    """
    frame, seasons = review_seasons(journal, now)
    closed, verdicts = journal.read("season"), list(journal.read("verdict").values())
    out = {"seasons": seasons, "finished": len(closed), "counted": sum(s["enough_evidence"] for s in closed.values()),
           "ended": final_verdict(journal) is not None,
           "decisions": {v["checkpoint"]: {"decision": v["decision"], "recorded_at": v["_at"].isoformat()} for v in verdicts},
           "result": None, "amendments": [a["reason"] for a in journal.read("amendment").values()]}
    if verdicts:
        out["result"] = {name: value for name, value in verdicts[-1].items() if name != "_at"}
    judged = [v for v in verdicts if v["checkpoint"] in map(str, DESIGN["decision_seasons"])]
    if judged:
        chosen = frame[frame["season"].isin(judged[-1]["seasons_used"])]
        level = DESIGN["secondary_confidence"]
        arms = {arm: drift.advantage(chosen, chosen[arm], confidence=level) for arm in ("C", "C2", "D", "E", "F", "R")}
        for arm in ("S", "S_after"):
            known = chosen[chosen[f"{arm}_known"]]
            arms[arm] = drift.advantage(known, known[arm], confidence=level)
            out["result"][f"{arm}_unknown"] = int((~chosen[f"{arm}_known"]).sum())
        out["result"] |= {"arms": arms, "claude_skill": drift.claude_skill(chosen), "sensitivity": drift.sensitivities(chosen)}
    return out


class Live:
    """Reads Upstox up to yesterday. Read-only."""

    def __init__(self, today: date):
        self.api, self.today, self._actions = Upstox(), today, {}

    def prices(self, keys: list[str]):
        return to_prices(self.api.history(keys, self.today - timedelta(days=400), self.today - timedelta(days=1)), keys)

    def actions(self, key: str):
        if key not in self._actions:
            self._actions[key] = self.api.actions(key)
        return self._actions[key]

    def minutes(self, key: str, day: date):
        return self.api.minutes(key, day)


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
    fix.add_argument("--dividends", type=float)
    commands.add_parser("amend").add_argument("reason")
    args = parser.parse_args()

    def clock() -> datetime:
        return datetime.now(timezone.utc)

    now = clock()
    today = now.astimezone(IST).date()
    journal = Journal(JOURNAL)
    check_history(journal, HEADS)
    out: object = None
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    if args.command == "register":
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
        out = daily(journal, Live(today), clock)
    elif args.command == "resolve":
        resolve(journal, args.event, args.factor, args.ex_date, args.source, now, args.dividends)
        out = "recorded"
    elif args.command == "amend":
        amend(journal, args.reason, now, commit)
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

"""
What the results experiment's page shows. It only reads.

The journal is opened in SQLite's read-only mode: looking at the page can't create it, add to it or
record a decision. Returns appear only once a decision point has been recorded by `daily` or `report`.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from research import results_drift as app
from src.experiment import results_drift as drift
from src.experiment.fingerprint import ROOT, code_fingerprint
from src.experiment.journal import Journal, JournalError
from src.experiment.nse_calendar import CALENDAR
from src.experiment.results_drift import DESIGN
from src.risk.india_charges import IST

UPSTOX_CHECK = ROOT / "data/validation/upstox_check.json"
POWER = ROOT / "research_log/results_drift_power.json"


class ReadOnlyJournal(Journal):
    def __init__(self, path: Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)


def _load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def readiness(registered: bool, now: datetime) -> list[dict]:
    """Each item is done, todo or problem when the computer can tell, and `you` when only a person can."""
    check, power, year = _load(UPSTOX_CHECK), _load(POWER), now.astimezone(IST).year
    upstox = ("todo", "Not run yet. See docs/research/2027-01-upstox-check.md")
    if check:
        found = [row["status"] for row in check["results"].values()]
        text = f"{check['checked_at'][:10]}: {found.count('pass')} passed, {found.count('fail')} failed, {found.count('review')} to review"
        upstox = ("problem" if "fail" in found else "you" if "review" in found else "done", text)
    current = bool(power) and power["code"] == code_fingerprint() and power["design"] == json.loads(json.dumps(DESIGN))
    items = [
        ("Simulation matches the current code", "done" if current else "problem",
         "The published odds belong to this version" if current else "Run research/results_drift_power.py again"),
        (f"NSE holidays for {year} are loaded", "done" if CALENDAR.covers(now.astimezone(IST).date()) else "problem",
         "Compare the dates with NSE's circular yourself"),
        ("Upstox check", *upstox),
        ("Allowed source of exact results times", "you",
         f"Needed for at least {DESIGN['minimum_reported_share'] * DESIGN['universe_size']:.0f} companies a season"),
        ("Independent review of the rules", "you", "Rules can't change after registration"),
        ("Someone runs the daily command from 08:00 to 09:10 on trading days", "you", "A missed morning makes those results late"),
        ("Registered", "done" if registered else "todo", "The rules are locked" if registered else "Last step, after everything above"),
    ]
    return [{"item": item, "status": status, "detail": detail} for item, status, detail in items]


def season_counts(journal: Journal, now: datetime) -> list[dict]:
    """Counts only. Nothing here hints at how any trade did."""
    undecided, unsettled = app.waiting(journal)
    decisions, outcomes, closed = journal.read("decision"), app.resolved_outcomes(journal), journal.read("season")
    events, scores, rows = journal.read("event"), journal.read("score"), []
    for season, universe in sorted(journal.read("universe").items()):
        mine = {k: d for k, d in decisions.items() if d["season"] == season}
        strong = [d for d in mine.values() if d.get("strong", False)]
        companies, recorded = len(universe["companies"]), sum(e["period"] == season for e in events.values())
        ended = closed.get(season)
        rows.append({
            "season": season, "companies": companies, "recorded": recorded,
            "needed": -int(-DESIGN["minimum_reported_share"] * companies // 1),
            "strong": len(strong), "others": sum(d["status"] == "ok" for d in mine.values()) - len(strong),
            "strong_weeks": len({date.fromisoformat(d["session"]).isocalendar()[:2] for d in strong}),
            "scored": sum(k in scores for k, e in events.items() if e["period"] == season),
            "late": sum(d["status"] == "late" for d in mine.values()),
            "no_data": sum(d["status"] in ("no_price", "unclear_action") for d in mine.values()),
            "waiting": sum(e["period"] == season for e in undecided.values()) + sum(d["season"] == season for d in unsettled.values()),
            "needs_review": sorted(k for k in mine if k in outcomes and app.needs_review(outcomes[k])),
            "state": "open" if ended is None else "counted" if ended["enough_evidence"] else "not counted",
            "reasons": ended["too_little_evidence"] if ended else []})
    return rows


def status(path: Path | None = None, heads: Path | None = None, now: datetime | None = None) -> dict:
    path, heads, now = path or app.JOURNAL, heads or app.HEADS, now or datetime.now(timezone.utc)
    out = {"state": "not registered", "message": "Nothing is being recorded yet.", "registered_at": None, "seasons": [],
           "decisions": [], "result": None, "next_decision": None, "amendments": [], "checked_at": now.isoformat(timespec="seconds")}
    if not path.exists():
        return {**out, "readiness": readiness(False, now)}
    journal = ReadOnlyJournal(path)
    try:
        app.check_history(journal, heads)
        found = journal.read("registration").get("design")
        if found is None:
            return {**out, "readiness": readiness(False, now)}
        out |= {"state": "running", "message": "Paper only. Results stay hidden until a decision point.",
                "registered_at": found["_at"].isoformat(), "seasons": season_counts(journal, now),
                "amendments": [a["reason"] for a in journal.read("amendment").values()]}
        verdicts = list(journal.read("verdict").values())
        out["decisions"] = [{"checkpoint": v["checkpoint"], "decision": v["decision"], "recorded_at": v["_at"].isoformat()} for v in verdicts]
        judged = [v for v in verdicts if v.get("primary")]
        if judged:
            out["result"] = {name: judged[-1]["primary"][name] for name in ("advantage", "low", "high", "events", "seasons")}
        if any(drift.is_final(v["decision"]) for v in verdicts):
            out |= {"state": "ended", "message": "The final decision is recorded and can't change."}
        else:
            reached = {v["checkpoint"] for v in verdicts}
            counted = sum(s["state"] == "counted" for s in out["seasons"])
            ahead = next(n for n in (DESIGN["futility_seasons"], *DESIGN["decision_seasons"]) if str(n) not in reached)
            out["next_decision"] = {"after": ahead, "counted": counted}
        app.registration(journal)
    except (JournalError, sqlite3.Error) as error:
        out |= {"state": "problem", "message": str(error)}
    return {**out, "readiness": readiness(True, now)}

"""
Rules of the quarterly-results drift experiment.

Everything that decides the outcome is in DESIGN. It is written to the journal when the
experiment is registered, and every later command refuses to run if it has changed.
The reasoning is in docs/research/2027-01-results-drift-preregistration.md.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd
from scipy.stats import t as student_t

from src.risk.india_charges import IST, delivery_charges, rates_on

DESIGN = {
    "version": 1,
    "universe_size": 500,
    "turnover_sessions": 126,
    "covered_companies": 30,
    "first_season_threshold": 0.04,
    "later_threshold_quantile": 0.8,      # of the previous season's reactions
    "cutoff_time": "18:30",
    "entry_time": "09:15",
    "holding_sessions": 20,
    "delay_sessions": 1,
    "slippage": 0.0015,                   # per side
    "stress_slippage": 0.0030,
    "trade_value": 50_000,                # rupees, used only to spread the flat demat fee
    "momentum_sessions": [252, 21],       # return from 252 to 21 sessions ago, must beat the universe median
    "claude_minimum_score": 4,
    "vanished_wait_sessions": 20,
    "vanished_return": -0.3,
    "gap_needing_review": 0.15,
    "season_open_days": 75,               # calendar days after the quarter ends
    "minimum_advantage": 0.01,
    "futility_advantage": -0.01,
    "futility_seasons": 2,
    "decision_seasons": [4, 8],
    "best_events_removed": 10,
    "confidence": 0.95,
    "secondary_confidence": 0.99,         # five secondary comparisons
    "resamples": 5000,
}


@dataclass
class Prices:
    """Opening and closing prices: one row per trading session, one column per instrument key."""

    open: pd.DataFrame
    close: pd.DataFrame

    def __post_init__(self) -> None:
        # A date counts as a session only when at least half the companies traded.
        sessions = self.close.notna().mean(axis=1) >= 0.5
        self.open, self.close = self.open[sessions].sort_index(), self.close[sessions].sort_index()


def at_ist(day: date, clock: str) -> datetime:
    return datetime.combine(day, time.fromisoformat(clock), IST)


def next_weekday(day: date) -> date:
    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def event_id(period: str, symbol: str) -> str:
    return f"{period}|{symbol}"


def reaction_session(published: datetime, sessions: pd.DatetimeIndex) -> int | None:
    """Position of the first session that opened after publication, or None if it hasn't traded yet."""
    local = published.astimezone(IST)
    day = local.date()
    if local >= at_ist(day, DESIGN["entry_time"]):
        day += timedelta(days=1)
    position = int(sessions.searchsorted(pd.Timestamp(day)))
    return position if position < len(sessions) else None


def momentum(prices: Prices, position: int) -> pd.Series:
    far, near = DESIGN["momentum_sessions"]
    if position < far:
        return pd.Series(np.nan, index=prices.close.columns)
    return prices.close.iloc[position - near] / prices.close.iloc[position - far] - 1


def threshold(season: str, decisions: dict[str, dict]) -> float:
    """The bar for a strong reaction: fixed in the first season, then set by the season before."""
    earlier = sorted({d["season"] for d in decisions.values() if d["season"] < season})
    reactions = [d["reaction"] for d in decisions.values()
                 if earlier and d["season"] == earlier[-1] and d["status"] == "ok"]
    return float(np.quantile(reactions, DESIGN["later_threshold_quantile"])) if reactions else DESIGN["first_season_threshold"]


def decide(key: str, event: dict, universe: dict, prices: Prices, bar: float, now: datetime) -> dict | None:
    """
    The locked decision for one results announcement, or None while its session isn't complete.

    Written after the next session could have opened, it is marked late and never counts.
    """
    published = datetime.fromisoformat(event["published_at"])
    position = reaction_session(published, prices.close.index)
    if position is None:
        return None
    day = prices.close.index[position].date()
    if now < at_ist(day, DESIGN["cutoff_time"]):
        return None
    deadline = at_ist(next_weekday(day), DESIGN["entry_time"])
    member = universe["companies"][event["symbol"]]
    out = {"season": event["period"], "symbol": event["symbol"], "session": day.isoformat(),
           "deadline": deadline.isoformat(), "threshold": bar, "status": "ok"}
    if now >= deadline:
        return {**out, "status": "late"}
    moves = prices.close.iloc[position] / prices.close.iloc[position - 1] - 1 if position else None
    own = np.nan if moves is None else moves.get(member["key"], np.nan)
    if not np.isfinite(own):
        return {**out, "status": "no_price"}
    past = momentum(prices, position)
    reaction = float(own - moves.mean())
    return {**out, "reaction": reaction, "strong": reaction >= bar, "covered": member["covered"],
            "momentum_ok": bool(past.get(member["key"], np.nan) > past.median())}


def _leg(prices: Prices, key: str, start: int) -> dict | None:
    """Return from one open to the open a holding period later. None while it is still running."""
    opens, end = prices.open[key], start + DESIGN["holding_sessions"]
    if start >= len(opens):
        return None
    if not np.isfinite(opens.iloc[start]):
        return {"status": "no_entry"}
    last = end + DESIGN["vanished_wait_sessions"]
    for i in range(end, min(last, len(opens) - 1) + 1):
        if np.isfinite(opens.iloc[i]):
            before = prices.close[key].iloc[start:i].ffill()
            gaps = opens.iloc[start + 1:i + 1].to_numpy() / before.to_numpy() - 1
            jump = bool(np.nanmax(np.abs(gaps)) > DESIGN["gap_needing_review"])
            return {"status": "review" if jump else "ok", "entry": float(opens.iloc[start]), "exit": float(opens.iloc[i]),
                    "entry_session": opens.index[start].date().isoformat(), "exit_session": opens.index[i].date().isoformat(),
                    "gross": float(opens.iloc[i] / opens.iloc[start] - 1)}
    if len(opens) <= last:
        return None
    return {"status": "ok", "vanished": True, "entry": float(opens.iloc[start]), "gross": DESIGN["vanished_return"],
            "entry_session": opens.index[start].date().isoformat()}


def settle(decision: dict, key: str, prices: Prices) -> dict | None:
    """Outcome for every reporter, traded or not, once both the normal and the delayed trade have ended."""
    sessions = prices.open.index
    position = sessions.get_indexer([pd.Timestamp(decision["session"])])[0]
    if position < 0 or key not in prices.open:
        return None
    normal = _leg(prices, key, position + 1)
    delayed = _leg(prices, key, position + 1 + DESIGN["delay_sessions"])
    return None if normal is None or delayed is None else {"normal": normal, "delayed": delayed}


def round_trip_cost(slippage: float, day: date) -> float:
    """Entry and exit cost as a fraction of the trade."""
    charges = delivery_charges("BUY", 1.0, day).total + delivery_charges("SELL", 1.0, day).total
    return 2 * slippage + charges + rates_on(day).demat_fee / DESIGN["trade_value"]


def random_picks(seed: str, group: pd.DataFrame) -> set[str]:
    """As many companies as the event rule chose that day, drawn at random from all who reported."""
    count = int(group["strong"].sum())
    rng = random.Random(hashlib.sha256(f"{seed}|{group['session'].iloc[0]}".encode()).hexdigest())
    return set(rng.sample(sorted(group.index), count))


def assemble(decisions: dict, outcomes: dict, scores: dict, picks: dict, seed: str) -> pd.DataFrame:
    """One row per finished event, with each arm's locked choice. Late scores and picks count as no opinion."""
    rows = {}
    for key, decision in decisions.items():
        outcome = outcomes.get(key)
        if decision["status"] != "ok" or outcome is None or outcome["normal"]["status"] != "ok":
            continue
        entry = date.fromisoformat(outcome["normal"]["entry_session"])
        # The real entry can come before the next weekday when NSE holds a weekend session.
        deadline = min(datetime.fromisoformat(decision["deadline"]), at_ist(entry, DESIGN["entry_time"]))
        if decision["_at"] >= deadline:
            continue
        score = scores[key]["score"] if key in scores and scores[key]["_at"] < deadline else np.nan
        delayed = outcome["delayed"]
        rows[key] = {
            "season": decision["season"], "session": decision["session"], "reaction": decision["reaction"],
            "strong": decision["strong"], "covered": decision["covered"], "momentum_ok": decision["momentum_ok"],
            "score": score, "picked": key in picks and picks[key]["_at"] < deadline,
            "gross": outcome["normal"]["gross"],
            "delayed_gross": delayed["gross"] if delayed["status"] == "ok" else np.nan,
            "net": outcome["normal"]["gross"] - round_trip_cost(DESIGN["slippage"], entry),
            "stressed_net": outcome["normal"]["gross"] - round_trip_cost(DESIGN["stress_slippage"], entry),
        }
    frame = pd.DataFrame.from_dict(rows, orient="index")
    if frame.empty:
        return frame
    iso = pd.to_datetime(frame["session"]).dt.isocalendar()
    frame["week"] = iso["year"].astype(str) + "-" + iso["week"].astype(str)
    # Drawn from every decision made that day, so the draw can't depend on how things turned out.
    decided = pd.DataFrame.from_dict({k: d for k, d in decisions.items() if d["status"] == "ok"}, orient="index")
    drawn = set().union(*(random_picks(seed, group) for _, group in decided.groupby("session")))
    frame["random"] = frame.index.isin(drawn)
    strong = frame["strong"].astype(bool)
    frame["C"], frame["C2"] = strong, strong & frame["covered"]
    frame["D"], frame["E"] = strong & frame["momentum_ok"], strong & (frame["score"] >= DESIGN["claude_minimum_score"])
    frame["F"], frame["R"] = frame["picked"], frame["random"]
    return frame


def advantage(frame: pd.DataFrame, chosen: pd.Series, net: str = "net", gross: str = "gross",
              confidence: float | None = None) -> dict | None:
    """
    Average return of the chosen events after costs, minus the average of the season's other
    reporters before costs.

    The range is the wider of two: resampling whole result weeks, and the spread between seasons.
    Weeks alone are too optimistic, because stocks that jumped on results can move together for a month.
    """
    data = frame.assign(chosen=chosen.astype(bool)).dropna(subset=[net, gross])
    blocks = []
    for _, season in data.groupby("season"):
        if season["chosen"].all() or not season["chosen"].any():
            continue
        weeks = season.groupby("week").apply(lambda w: pd.Series({
            "picked_sum": w.loc[w["chosen"], net].sum(), "picked": w["chosen"].sum(),
            "other_sum": w.loc[~w["chosen"], gross].sum(), "others": (~w["chosen"]).sum()}), include_groups=False)
        blocks.append(weeks.to_numpy(dtype=float))
    if not blocks:
        return None

    def estimate(totals: list[np.ndarray]) -> np.ndarray:
        with np.errstate(divide="ignore", invalid="ignore"):
            parts = [(t[:, 0] - t[:, 1] * t[:, 2] / t[:, 3], t[:, 1]) for t in totals]
            return np.sum([p[0] for p in parts], axis=0) / np.sum([p[1] for p in parts], axis=0)

    rng = np.random.default_rng(20270102)
    draws = estimate([b[rng.integers(0, len(b), (DESIGN["resamples"], len(b)))].sum(axis=1) for b in blocks])
    draws = draws[np.isfinite(draws)]
    tail = (1 - (confidence or DESIGN["confidence"])) / 2
    centre = float(estimate([b.sum(axis=0, keepdims=True) for b in blocks])[0])
    low, high = float(np.quantile(draws, tail)), float(np.quantile(draws, 1 - tail))
    if len(blocks) > 1:
        by_season = [estimate([b.sum(axis=0, keepdims=True)])[0] for b in blocks]
        margin = float(student_t.ppf(1 - tail, len(blocks) - 1) * np.std(by_season, ddof=1) / np.sqrt(len(blocks)))
        low, high = min(low, centre - margin), max(high, centre + margin)
    return {"advantage": centre, "low": low, "high": high,
            "events": int(sum(b[:, 1].sum() for b in blocks)), "seasons": len(blocks)}


def claude_skill(frame: pd.DataFrame) -> dict | None:
    """Does Claude's score rank later returns beyond what the market reaction already explains?"""
    data = frame.dropna(subset=["score"])
    if len(data) < 30:
        return None
    ranks = data.groupby("season")[["score", "reaction", "gross"]].rank(pct=True)
    ranks -= ranks.groupby(data["season"]).transform("mean")

    def partial(values: np.ndarray) -> float:
        score, reaction, later = values.T
        base = reaction @ reaction
        left, right = score - reaction * (score @ reaction) / base, later - reaction * (later @ reaction) / base
        scale = np.sqrt((left @ left) * (right @ right))
        return float(left @ right / scale) if scale > 0 else np.nan

    groups = [ranks.loc[index].to_numpy() for index in data.groupby("week").groups.values()]
    rng = np.random.default_rng(20270102)
    draws = [partial(np.vstack([groups[i] for i in rng.integers(0, len(groups), len(groups))])) for _ in range(1000)]
    tail = (1 - DESIGN["secondary_confidence"]) / 2
    return {"correlation": partial(ranks.to_numpy()), "low": float(np.nanquantile(draws, tail)),
            "high": float(np.nanquantile(draws, 1 - tail)), "scored": len(data)}


def verdict(frame: pd.DataFrame, seasons: int) -> dict:
    """Apply the registered decision rules. Only the listed season counts can produce a decision."""
    main = advantage(frame, frame["C"])
    if main is None:
        return {"decision": "no events", "primary": None}
    checks = {"primary": main}
    if seasons == DESIGN["futility_seasons"]:
        return {**checks, "decision": "stop: no effect" if main["advantage"] < DESIGN["futility_advantage"] else "continue"}
    if seasons not in DESIGN["decision_seasons"]:
        return {**checks, "decision": "continue"}
    best = frame.loc[frame["C"], "net"].nlargest(DESIGN["best_events_removed"]).index
    trimmed = frame.drop(index=best)
    checks["double_slippage"] = advantage(frame, frame["C"], net="stressed_net")
    checks["without_best"] = advantage(trimmed, trimmed["C"])
    later = frame.assign(delayed_net=frame["delayed_gross"] - (frame["gross"] - frame["net"]))
    checks["one_day_late"] = advantage(later, later["C"], net="delayed_net", gross="delayed_gross")
    robust = all(checks[name] and checks[name]["advantage"] > 0 for name in ("double_slippage", "without_best"))
    if main["advantage"] >= DESIGN["minimum_advantage"] and main["low"] > 0 and robust:
        decision = "pass to extended paper trading"
    elif main["advantage"] <= 0 or main["high"] < DESIGN["minimum_advantage"]:
        decision = "fail: abandon"
    else:
        decision = "inconclusive: stop" if seasons == DESIGN["decision_seasons"][-1] else "inconclusive: continue unchanged"
    return {**checks, "decision": decision}

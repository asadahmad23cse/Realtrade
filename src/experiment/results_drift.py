"""
Rules of the quarterly-results drift experiment.

Everything that decides the outcome is in DESIGN. It is written to the journal when the
experiment is registered, and every later command refuses to run if it has changed.
The reasoning is in docs/research/2027-01-results-drift-preregistration.md.
"""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd
from scipy.stats import t as student_t

from src.experiment import corporate_actions
from src.experiment.corporate_actions import Action
from src.experiment.nse_calendar import CALENDAR, CalendarError
from src.risk.india_charges import IST, delivery_charges, rates_on

DESIGN = {
    "version": 4,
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
    "secondary_confidence": 1 - 0.05 / 8,  # arms C2, D, E, F, S, S_after, R and Claude's ranking
    "average_ignores_moves_above": 0.25,  # one company's split must not shift the market average
    # Minimum evidence. With 10% noise per trade, 100 trades give a standard error equal to the 1%
    # hurdle; 40 in each of four seasons gives 0.8%, and no single season can carry the result.
    "minimum_strong": 40,                 # per season
    "minimum_others": 100,
    "minimum_strong_weeks": 4,
    "minimum_reported_share": 0.8,        # of the season's companies, so none are left out by choice
    "maximum_missing_share": 0.1,         # of recorded events without a usable decision and outcome
    "maximum_seasons": 10,                # calendar seasons, including those with too little evidence
    # Secondary variant S: also counts the move after a market-hours announcement on the same day.
    "close_time": "15:30",                # end of continuous trading
    "auction_end": "15:50",               # closing auction, matching included, since 7 December 2026
    "same_day_base_minutes": 15,          # oldest acceptable last trade before the announcement
    "same_day_start_minutes": 15,         # S_after: longest acceptable wait for the first trade after it
    "minute_gap": 15,                     # longest gap between two trades of a share that day
    "minute_close_gap": 5,                # its last trade must be this close to the end of trading
    "minute_close_tolerance": 0.01,       # and within this of the official closing price
    "index_missing_minutes": 5,           # the market index is published every minute
    "index_frozen_minutes": 5,            # an index that stops moving for longer is stale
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
        # Muhurat evenings trade for an hour; the calendar counts them as closed.
        full = np.array([not CALENDAR.covers(d.date()) or CALENDAR.is_session(d.date()) for d in self.close.index], dtype=bool)
        self.open, self.close = self.open[sessions & full].sort_index(), self.close[sessions & full].sort_index()

    def check_calendar(self) -> None:
        """Every NSE session in the covered years must be present, or sessions would be counted wrongly."""
        days = self.close.index
        for stamp in pd.bdate_range(days[0], days[-1]).union(days):
            if CALENDAR.covers(stamp.date()) and CALENDAR.is_session(stamp.date()) != (stamp in days):
                raise CalendarError(f"Prices and the NSE calendar disagree about {stamp.date()}")


def at_ist(day: date, clock: str) -> datetime:
    return datetime.combine(day, time.fromisoformat(clock), IST)


def event_id(period: str, symbol: str) -> str:
    return f"{period}|{symbol}"


def reaction_day(published: datetime) -> date:
    """The first NSE session that opened after publication."""
    local = published.astimezone(IST)
    day = local.date()
    if local >= at_ist(day, DESIGN["entry_time"]):
        day += timedelta(days=1)
    return CALENDAR.session_on_or_after(day)


def time_precision(text: str) -> str:
    """How exactly a publication time was written: 13:00 is a `minute`, 13:00:00 a `second`, 13 only an `hour`."""
    found = re.search(r"[T ](\d{2})(?::?(\d{2}))?(?::?(\d{2}))?", text.strip())
    if not found:
        return "day"
    return "second" if found[3] else "minute" if found[2] else "hour"


def session_minutes(bars: pd.DataFrame | None, day: date, close: float | None = None) -> tuple[str, pd.DataFrame | None]:
    """
    One day's usable one-minute bars of continuous trading, or why they can't be trusted.

    A feed that stops early, or repeats an old price, looks like a calm market. So the whole session is
    checked, not just the bars that are used. close: a share's official closing price that day. Without
    it the bars are the market index, which has no volume but must have a value for every minute.
    """
    if bars is None or bars.empty:
        return "no_minutes", None
    if bars.index.tz is None or not bars.index.is_monotonic_increasing or bars.index.has_duplicates:
        return "bad_times", None
    local = bars.index.tz_convert(IST)
    if any(t.date() != day or t.second or t.microsecond for t in local):
        return "bad_times", None
    opening, closing = at_ist(day, DESIGN["entry_time"]), at_ist(day, DESIGN["close_time"])
    bars = bars[(bars.index >= opening) & (bars.index < closing)]
    values = bars[["open", "close"]].to_numpy()
    if not (np.isfinite(values).all() and (values > 0).all()):
        return "bad_prices", None
    minute = pd.Timedelta(minutes=1)
    if close is None:
        expected = int((closing - opening) / minute)
        if expected - len(bars) > DESIGN["index_missing_minutes"] or closing - bars.index[-1] > minute:
            return "incomplete", None
        unchanged = bars["close"].diff().eq(0)
        if unchanged.groupby((~unchanged).cumsum()).sum().max() > DESIGN["index_frozen_minutes"]:
            return "stale", None
        return "ok", bars
    bars = bars[bars["volume"] > 0]  # a minute without trades repeats an old price
    if bars.empty:
        return "stale", None
    if closing - (bars.index[-1] + minute) > timedelta(minutes=DESIGN["minute_close_gap"]):
        return "incomplete", None
    edges = pd.DatetimeIndex([pd.Timestamp(opening) - minute]).append(bars.index.tz_convert(IST))
    if (edges[1:] - edges[:-1]).max() - minute > timedelta(minutes=DESIGN["minute_gap"]):
        return "incomplete", None
    if not abs(bars["close"].iloc[-1] / close - 1) <= DESIGN["minute_close_tolerance"]:
        return "close_differs", None
    return "ok", bars


def same_day_moves(event: dict, minutes: pd.DataFrame | None, index_minutes: pd.DataFrame | None, close: float = np.nan) -> dict:
    """
    The company's and the market's move on the day of a market-hours announcement, from two starting points.

    minutes: one-minute bars indexed by start time. close: the share's official closing price that day.
    before: the last bar that had ended at publication. It can include up to `gap_seconds` of trading from
        before the announcement, so an early leak in that gap is counted.
    after: the open of the first bar that began after publication. It contains nothing from before the
        announcement, but misses the reaction during the first `missed_seconds`.
    A time written without seconds may be up to 59 seconds later than it says; both starting points allow for that.
    Any doubt about either set of bars makes the whole observation unknown.
    """
    published = datetime.fromisoformat(event["published_at"]).astimezone(IST)
    day = published.date()
    if not CALENDAR.is_session(day) or not at_ist(day, DESIGN["entry_time"]) <= published < at_ist(day, DESIGN["auction_end"]):
        return {"before": "outside_hours", "after": "outside_hours"}
    if published >= at_ist(day, DESIGN["close_time"]):  # the auction price may hold part of the reaction
        return {"before": "closing_auction", "after": "closing_auction"}
    if event.get("time_source") != "exchange" or event.get("time_precision") not in ("minute", "second"):
        return {"before": "unreliable_time", "after": "unreliable_time"}
    status, minutes = session_minutes(minutes, day, close)
    if status != "ok":
        return {"before": status, "after": status}
    status, index_minutes = session_minutes(index_minutes, day)
    if status != "ok":
        return {"before": f"index_{status}", "after": f"index_{status}"}
    unsure = 0 if event["time_precision"] == "second" else 59
    latest = published + timedelta(seconds=unsure)
    out = {"timing": {"time_uncertainty_seconds": unsure}}

    def move(bars: pd.DataFrame, start: float) -> float:
        return float(bars["close"].iloc[-1] / start - 1)

    def last_ended(bars: pd.DataFrame) -> pd.DataFrame:
        ended = bars.index + pd.Timedelta(minutes=1)
        recent = published - ended <= timedelta(minutes=DESIGN["same_day_base_minutes"])
        return bars[(ended <= published) & recent].tail(1)

    base, index_base = last_ended(minutes), last_ended(index_minutes)
    if base.empty or index_base.empty:
        out["before"] = "no_clean_base"
    else:
        ended = base.index[0] + pd.Timedelta(minutes=1)
        gap = (published - ended).total_seconds()
        # The bar's last trade happened somewhere inside its minute, so its age is only known as a range.
        out["timing"] |= {"base_bar_start": base.index[0].isoformat(), "base_price": float(base["close"].iloc[0]),
                          "gap_seconds": gap, "base_age_seconds": [gap, gap + 60 + unsure]}
        out |= {"before": "ok", "before_moves": [move(minutes, base["close"].iloc[0]), move(index_minutes, index_base["close"].iloc[0])]}

    first = minutes[(minutes.index >= latest)
                    & (minutes.index <= latest + timedelta(minutes=DESIGN["same_day_start_minutes"]))].head(1)
    if first.empty or first.index[0] not in index_minutes.index:
        out["after"] = "no_clean_start"
    else:
        begins = first.index[0]
        out["timing"] |= {"after_bar_start": begins.isoformat(), "after_price": float(first["open"].iloc[0]),
                          "missed_seconds": (begins - published).total_seconds()}
        out |= {"after": "ok", "after_moves": [move(minutes, first["open"].iloc[0]), move(index_minutes, index_minutes.loc[begins, "open"])]}
    return out


def momentum(prices: Prices, position: int) -> pd.Series:
    far, near = DESIGN["momentum_sessions"]
    if position < far:
        return pd.Series(np.nan, index=prices.close.columns)
    return prices.close.iloc[position - near] / prices.close.iloc[position - far] - 1


def own_momentum(prices: Prices, key: str, position: int, actions: list[Action]) -> float:
    """One company's momentum with its bonuses and splits put back. Missing if any of them is unclear."""
    far, near = DESIGN["momentum_sessions"]
    if position < far:
        return np.nan
    window = prices.close[key].iloc[position - far:position - near + 1]
    total, value = window.iloc[-1] / window.iloc[0], 1.0
    for ex_day in {a.ex_date for a in actions if a.kind != "dividend"}:
        place = int(window.index.searchsorted(pd.Timestamp(ex_day)))
        if 0 < place < len(window):
            same_day = [a for a in actions if a.ex_date == ex_day]
            pair = window.iloc[place - 1:place + 1]
            factor = corporate_actions.share_factor(same_day, *pair) if pair.notna().all() else None
            if factor is None:
                return np.nan
            value *= factor
    return float(total * value - 1)


def threshold(season: str, decisions: dict[str, dict], field: str = "reaction") -> float:
    """The bar for a strong reaction: fixed in the first season, then set by the season before."""
    earlier = sorted({d["season"] for d in decisions.values() if d["season"] < season})
    reactions = [d[field] for d in decisions.values()
                 if earlier and d["season"] == earlier[-1] and d["status"] == "ok" and d.get(field) is not None]
    return float(np.quantile(reactions, DESIGN["later_threshold_quantile"])) if reactions else DESIGN["first_season_threshold"]


def decision_due(event: dict, prices: Prices, now: datetime) -> bool:
    """True once the reaction session is over and its prices have arrived."""
    day = reaction_day(datetime.fromisoformat(event["published_at"]))
    return now >= at_ist(day, DESIGN["cutoff_time"]) and prices.close.index[-1].date() >= day


def decide(event: dict, universe: dict, prices: Prices, bars: dict[str, float], now: datetime,
           actions: list[Action] = (), minutes: pd.DataFrame | None = None,
           index_minutes: pd.DataFrame | None = None) -> dict | None:
    """
    The locked decision for one results announcement, or None while its session isn't complete.

    Written after the next NSE session has opened, it is marked late and never counts.
    """
    if not decision_due(event, prices, now):
        return None
    day = reaction_day(datetime.fromisoformat(event["published_at"]))
    deadline = at_ist(CALENDAR.session_after(day), DESIGN["entry_time"])
    member = universe["companies"][event["symbol"]]
    key = member["key"]
    out = {"season": event["period"], "symbol": event["symbol"], "session": day.isoformat(),
           "deadline": deadline.isoformat(), "threshold": bars["reaction"],
           "threshold_same_day": bars["reaction_same_day"], "threshold_after_minute": bars["reaction_after_minute"],
           "status": "ok"}
    if now >= deadline:
        return {**out, "status": "late"}
    position = prices.close.index.get_loc(pd.Timestamp(day))
    if position == 0 or key not in prices.close:
        return {**out, "status": "no_price"}
    previous, last = prices.close[key].iloc[position - 1], prices.close[key].iloc[position]
    if not (np.isfinite(previous) and np.isfinite(last)):
        return {**out, "status": "no_price"}
    own = corporate_actions.day_move(list(actions), prices.close.index, position, previous, last)
    if own is None:
        return {**out, "status": "unclear_action"}
    moves = prices.close.iloc[position] / prices.close.iloc[position - 1] - 1
    market = float(moves[moves.abs() <= DESIGN["average_ignores_moves_above"]].mean())
    past, mine = momentum(prices, position), own_momentum(prices, key, position, list(actions))
    reaction = float(own - market)
    out |= {"reaction": reaction, "strong": reaction >= bars["reaction"], "covered": member["covered"],
            "momentum_ok": bool(mine > past.median())}

    sameday = same_day_moves(event, minutes, index_minutes, float(previous))  # results came out on the previous session
    if "timing" in sameday:
        out["same_day_timing"] = sameday["timing"]
    for name, suffix in (("before", "same_day"), ("after", "after_minute")):
        status, combined = sameday[name], None
        if status in ("ok", "outside_hours"):
            moved, index_moved = sameday.get(f"{name}_moves", (0.0, 0.0))
            combined = (1 + moved) * (1 + own) - (1 + index_moved) * (1 + market)
        out |= {f"{suffix}_status": status, f"reaction_{suffix}": combined,
                f"strong_{suffix}": None if combined is None else bool(combined >= bars[f"reaction_{suffix}"])}
    return out


def _leg(prices: Prices, key: str, start: int, actions: list[Action]) -> dict | None:
    """Result from one open to the open a holding period later. None while it is still running."""
    opens, closes = prices.open[key], prices.close[key]
    if start >= len(opens):
        return None
    if not np.isfinite(opens.iloc[start]):
        return {"status": "no_entry"}
    dates = {"entry_session": opens.index[start].date().isoformat()}
    end = start + DESIGN["holding_sessions"]
    last = end + DESIGN["vanished_wait_sessions"]
    for i in range(end, min(last, len(opens) - 1) + 1):
        if np.isfinite(opens.iloc[i]):
            result = corporate_actions.holding_return(actions, opens, closes, start, i, DESIGN["gap_needing_review"])
            return {**dates, "exit_session": opens.index[i].date().isoformat(), **result}
    if len(opens) <= last:
        return None
    return {**dates, "status": "ok", "vanished": True, "entry": float(opens.iloc[start]),
            "gross": DESIGN["vanished_return"], "price_only": DESIGN["vanished_return"]}


def settle(decision: dict, key: str, prices: Prices, actions: list[Action] = ()) -> dict | None:
    """Outcome for every reporter, traded or not, once both the normal and the delayed trade have ended."""
    position = prices.open.index.get_indexer([pd.Timestamp(decision["session"])])[0]
    if position < 0 or key not in prices.open:
        return None
    normal = _leg(prices, key, position + 1, list(actions))
    delayed = _leg(prices, key, position + 1 + DESIGN["delay_sessions"], list(actions))
    return None if normal is None or delayed is None else {"normal": normal, "delayed": delayed}


def round_trip_cost(slippage: float, day: date) -> float:
    """Entry and exit cost as a fraction of the trade."""
    charges = delivery_charges("BUY", 1.0, day).total + delivery_charges("SELL", 1.0, day).total
    return 2 * slippage + charges + rates_on(day).demat_fee / DESIGN["trade_value"]


def random_picks(seed: str, group: pd.DataFrame) -> set[str]:
    """As many companies as the event rule chose that day, drawn at random from all who reported for that season."""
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
        # The real entry comes earlier than planned if NSE held a session the calendar didn't list.
        deadline = min(datetime.fromisoformat(decision["deadline"]), at_ist(entry, DESIGN["entry_time"]))
        if decision["_at"] >= deadline:
            continue
        score = scores[key]["score"] if key in scores and scores[key]["_at"] < deadline else np.nan
        delayed = outcome["delayed"]
        rows[key] = {
            "season": decision["season"], "session": decision["session"], "reaction": decision["reaction"],
            "strong": decision["strong"], "covered": decision["covered"], "momentum_ok": decision["momentum_ok"],
            "score": score, "picked": key in picks and picks[key]["_at"] < deadline,
            "strong_same_day": decision.get("strong_same_day"), "strong_after_minute": decision.get("strong_after_minute"),
            "gross": outcome["normal"]["gross"], "price_only": outcome["normal"]["price_only"],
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
    drawn = set().union(*(random_picks(seed, group) for _, group in decided.groupby(["season", "session"])))
    frame["random"] = frame.index.isin(drawn)
    strong = frame["strong"].astype(bool)
    frame["C"], frame["C2"] = strong, strong & frame["covered"]
    frame["D"], frame["E"] = strong & frame["momentum_ok"], strong & (frame["score"] >= DESIGN["claude_minimum_score"])
    frame["F"], frame["R"] = frame["picked"], frame["random"]
    frame["S"] = frame["strong_same_day"].eq(True)
    frame["S_known"] = frame["strong_same_day"].notna()
    frame["S_after"] = frame["strong_after_minute"].eq(True)
    frame["S_after_known"] = frame["strong_after_minute"].notna()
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
        picked = season["chosen"].to_numpy()
        _, week = np.unique(season["week"].to_numpy(), return_inverse=True)
        columns = (np.where(picked, season[net], 0.0), picked, np.where(picked, 0.0, season[gross]), ~picked)
        blocks.append(np.column_stack([np.bincount(week, weights=c) for c in columns]))
    if not blocks:
        return None

    def estimate(totals: list[np.ndarray]) -> np.ndarray:
        with np.errstate(divide="ignore", invalid="ignore"):
            parts = [(t[:, 0] - t[:, 1] * t[:, 2] / t[:, 3], t[:, 1]) for t in totals]
            return np.sum([p[0] for p in parts], axis=0) / np.sum([p[1] for p in parts], axis=0)

    rng = np.random.default_rng(20270102)
    draws = estimate([rng.multinomial(len(b), np.full(len(b), 1 / len(b)), DESIGN["resamples"]) @ b for b in blocks])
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


def evidence_problems(frame: pd.DataFrame, seasons: int) -> dict[str, list[str]]:
    """Why each season's evidence is too thin to judge. Counts only: returns play no part."""
    problems = {}
    for name, season in frame.groupby("season") if len(frame) else []:
        strong = season["C"].astype(bool)
        found = {
            "strong reactions": (int(strong.sum()), DESIGN["minimum_strong"]),
            "other reporters": (int((~strong).sum()), DESIGN["minimum_others"]),
            "weeks with strong reactions": (season.loc[strong, "week"].nunique(), DESIGN["minimum_strong_weeks"]),
        }
        short = [f"{have} {what}, {need} needed" for what, (have, need) in found.items() if have < need]
        if short:
            problems[str(name)] = short
    present = frame["season"].nunique() if len(frame) else 0
    if present != seasons:
        problems["all"] = [f"{present} seasons have results, {seasons} needed"]
    return problems


def sensitivities(frame: pd.DataFrame) -> dict:
    """The primary result under other reasonable choices. None of these can change the decision."""
    other = frame.assign(price_net=frame["price_only"] - (frame["gross"] - frame["net"]),
                         late_net=frame["delayed_gross"] - (frame["gross"] - frame["net"]))
    return {
        "same_costs_for_both_groups": advantage(other, other["C"], net="net", gross="net"),
        "no_costs_for_either_group": advantage(other, other["C"], net="gross", gross="gross"),
        "without_dividends": advantage(other, other["C"], net="price_net", gross="price_only"),
        "one_day_late": advantage(other, other["C"], net="late_net", gross="delayed_gross"),
    }


def verdict(frame: pd.DataFrame, seasons: int) -> dict:
    """
    Apply the registered decision rules. Only the listed season counts can produce a decision,
    and every one of those seasons must hold enough evidence by itself.
    """
    problems = evidence_problems(frame, seasons)
    if problems:
        return {"decision": "insufficient evidence", "problems": problems, "primary": None}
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
    robust = all(checks[name] and checks[name]["advantage"] > 0 for name in ("double_slippage", "without_best"))
    if main["advantage"] >= DESIGN["minimum_advantage"] and main["low"] > 0 and robust:
        decision = "pass to extended paper trading"
    elif main["advantage"] <= 0 or main["high"] < DESIGN["minimum_advantage"]:
        decision = "fail: abandon"
    else:
        decision = "inconclusive: stop" if seasons == DESIGN["decision_seasons"][-1] else "inconclusive: continue unchanged"
    return {**checks, "decision": decision}


def is_final(decision: str) -> bool:
    return not decision.endswith(("continue", "continue unchanged"))


def checkpoints(frame: pd.DataFrame, finished: list[tuple[str, bool]], known: dict[str, str] | None = None) -> list[dict]:
    """
    Every decision point reached, in order, up to the first final decision. Later seasons can't undo it.

    finished: finished seasons in order, and whether each holds enough evidence to count.
    known: decisions already recorded. They stand, and are not calculated again.
    Both the real report and the power simulation use this function.
    """
    known, finished, reached = known or {}, finished[:DESIGN["maximum_seasons"]], []
    counted = [name for name, enough in finished if enough]
    for number in (DESIGN["futility_seasons"], *DESIGN["decision_seasons"]):
        if number > len(counted):
            break
        used, key = counted[:number], str(number)
        result = {"decision": known[key]} if key in known else verdict(frame[frame["season"].isin(used)], number)
        reached.append({"checkpoint": key, "seasons_used": used, **result})
        if is_final(result["decision"]):
            return reached
    if len(finished) == DESIGN["maximum_seasons"]:
        reached.append({"checkpoint": "maximum", "seasons_used": counted,
                        "decision": "insufficient evidence after the maximum number of seasons: stop"})
    return reached

"""NSE trading hours, and how fresh a price is. A connection says nothing about freshness; only the price's own time does."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from src.experiment.nse_calendar import CALENDAR
from src.risk.india_charges import IST

# Cash market since 7 December 2026. The closing auction is only for shares with futures and options.
PHASES = [(time(9, 0), "pre-open", "Pre-open"), (time(9, 15), "open", "Open"), (time(15, 30), "auction", "Closing auction"),
          (time(15, 50), "post-close", "Post-close"), (time(16, 0), "closed", "Closed")]


def is_session(day: date) -> bool:
    """Before the loaded calendar starts, weekdays are assumed; that only affects how old data is labelled."""
    return CALENDAR.is_session(day) if CALENDAR.covers(day) else day.weekday() < 5


def last_completed(now: datetime) -> date:
    now = now.astimezone(IST)
    day = now.date() if now.time() >= time(16, 0) else now.date() - timedelta(days=1)
    while not is_session(day):
        day -= timedelta(days=1)
    return day


def sessions_between(older: date, newer: date) -> int:
    return sum(is_session(older + timedelta(days=n)) for n in range(1, (newer - older).days + 1))


def market(now: datetime) -> dict:
    now = now.astimezone(IST)
    day, known = now.date(), CALENDAR.covers(now.date())
    phase, label = "closed", "Closed"
    if is_session(day):
        for start, name, text in PHASES:
            if now.time() >= start:
                phase, label = name, text
    upcoming = day if is_session(day) and now.time() < time(9, 15) else day + timedelta(days=1)
    while not is_session(upcoming):
        upcoming += timedelta(days=1)
    if phase == "closed" and not is_session(day):
        label = "Weekend" if day.weekday() >= 5 else "Holiday"
    return {"phase": phase, "label": label, "today_is_session": is_session(day), "next_open": datetime.combine(upcoming, time(9, 15), IST).isoformat(),
            "last_completed": last_completed(now).isoformat(), "calendar_known": known}


def freshness(day: date | None, now: datetime, moving: bool = False) -> dict:
    """
    moving: the source updates during the day.

    state is delayed (today, still changing), eod (the latest finished session), stale or unavailable.
    Nothing here is ever `live`: no licensed real-time feed is connected.
    """
    if day is None:
        return {"state": "unavailable", "label": "Unavailable", "behind": None}
    behind = sessions_between(day, last_completed(now)) if day < last_completed(now) else 0
    if behind:
        return {"state": "stale", "label": f"{behind} session{'s' if behind > 1 else ''} old", "behind": behind}
    today = now.astimezone(IST).date()
    if moving and day == today and market(now)["phase"] != "closed":
        return {"state": "delayed", "label": "Delayed", "behind": 0}
    return {"state": "eod", "label": "End of day", "behind": 0}

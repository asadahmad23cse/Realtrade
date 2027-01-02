"""
NSE equity trading days, from NSE's yearly circular (nse_holidays.json).

2027-10-29 has only a short evening session (Muhurat trading), so it counts as closed.
A year that isn't in the file is an error, never a guess. If NSE adds a holiday or a weekend
session, update the file with the new circular's number; each version used goes into the journal.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

FILE = Path(__file__).with_name("nse_holidays.json")


class CalendarError(RuntimeError):
    """The calendar doesn't cover a date, or disagrees with the prices."""


class NseCalendar:
    def __init__(self, years: dict[str, dict] | None = None):
        self.years = years if years is not None else json.loads(FILE.read_text(encoding="utf-8"))

    def covers(self, day: date) -> bool:
        return str(day.year) in self.years

    def is_session(self, day: date) -> bool:
        if not self.covers(day):
            raise CalendarError(f"No NSE holiday list for {day.year}: add that year's circular to {FILE.name}")
        year = self.years[str(day.year)]
        if day.weekday() >= 5:
            return day.isoformat() in year["weekend_sessions"]
        return day.isoformat() not in year["closed"]

    def session_on_or_after(self, day: date) -> date:
        while not self.is_session(day):
            day += timedelta(days=1)
        return day

    def session_after(self, day: date) -> date:
        return self.session_on_or_after(day + timedelta(days=1))


CALENDAR = NseCalendar()

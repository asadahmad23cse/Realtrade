"""
Dividends, bonuses and splits between two dates.

It is not documented whether Upstox's prices are already adjusted for splits, so the price itself
decides: a 1:1 bonus either halves the price on the ex-date (raw) or doesn't (adjusted).
When the price doesn't clearly say which, a person has to confirm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
import pandas as pd

CLEAR = 0.35  # how close the observed move must be to "adjusted" (0) or "raw" (1)


@dataclass(frozen=True)
class Action:
    ex_date: date
    kind: str     # dividend | shares | other
    value: float  # rupees per share, or shares held afterwards for each one before
    text: str = ""

    def to_dict(self) -> dict:
        return {"ex_date": self.ex_date.isoformat(), "kind": self.kind, "value": self.value, "text": self.text}


def parse_upstox(body: dict) -> list[Action]:
    """Read the documented corporate-actions answer. Anything unrecognised becomes `other`, for a person to check."""
    if body.get("status") != "success":
        raise ValueError(f"Upstox answered: {body.get('errors') or body.get('status')}")
    found = {}
    for row in body["data"]:
        name, ratio = str(row.get("name", "")).strip(), row.get("ratio")
        details = {str(d.get("name", "")).lower(): d.get("value") for d in row.get("event_details") or []}
        ex_text = next((v for k, v in details.items() if k.startswith("ex") and v), row.get("expiry_date"))
        if not ex_text:
            continue  # announced, but without an ex-date nothing has happened to the price yet
        ex_date = datetime.strptime(ex_text, "%d %b %Y").date()
        kind, value = "other", 0.0
        try:
            if name.lower() == "dividend":
                kind, value = "dividend", float(row["amount"])
            elif name.lower() in ("bonus", "split"):
                first, second = (float(x) for x in str(ratio).split(":"))
                # Bonus 1:2 is one new share for every two held. A split's order varies, but it only ever adds shares.
                value = 1 + first / second if name.lower() == "bonus" else max(first, second) / min(first, second)
                kind = "shares"
            if kind != "other" and not (math.isfinite(value) and value > 0):
                kind, value = "other", 0.0
        except (TypeError, ValueError, KeyError, ZeroDivisionError):
            kind, value = "other", 0.0
        action = Action(ex_date, kind, value, f"{name} {ratio or ''}".strip())
        found[(ex_date, kind, value)] = action
    return sorted(found.values(), key=lambda a: a.ex_date)


def _between(actions: list[Action], after: pd.Timestamp, until: pd.Timestamp) -> list[Action]:
    return [a for a in actions if after < pd.Timestamp(a.ex_date) <= until]


def share_factor(actions: list[Action], before: float, after: float) -> float | None:
    """Shares to count per share held, from one day's actions and the price move. None if unclear."""
    if any(a.kind == "other" for a in actions):
        return None
    factor = math.prod(a.value for a in actions if a.kind == "shares")
    if abs(factor - 1) < 1e-9:
        return 1.0
    shown = -math.log(after / before) / math.log(factor)
    if abs(shown) <= CLEAR:
        return 1.0  # already adjusted
    return factor if abs(shown - 1) <= CLEAR else None


def day_move(actions: list[Action], sessions: pd.DatetimeIndex, position: int, before: float, after: float) -> float | None:
    """One session's return with that day's dividend and share changes put back. None if unclear."""
    today = _between(actions, sessions[position - 1], sessions[position])
    factor = share_factor(today, before, after)
    if factor is None:
        return None
    return (after * factor + sum(a.value for a in today if a.kind == "dividend")) / before - 1


def holding_return(actions: list[Action], opens: pd.Series, closes: pd.Series, start: int, end: int, biggest_gap: float) -> dict:
    """
    Return from the open at `start` to the open at `end`, including dividends and share changes.

    status is `review` when a person must confirm what happened.
    """
    entry, leaving = float(opens.iloc[start]), float(opens.iloc[end])
    inside = _between(actions, opens.index[start], opens.index[end])
    held, cash, clear = 1.0, 0.0, True
    # A dividend and a share change together leave open which shares the dividend was for.
    if any(a.kind == "dividend" for a in inside) and any(a.kind == "shares" for a in inside):
        clear = False
    previous = float(closes.iloc[start]) if np.isfinite(closes.iloc[start]) else entry
    last = start
    for i in range(start + 1, end + 1):
        price = opens.iloc[i]
        if np.isfinite(price):
            today = _between(actions, opens.index[last], opens.index[i])
            factor = share_factor(today, previous, float(price))
            paid = sum(a.value for a in today if a.kind == "dividend")
            if factor is None or abs((price * (factor or 1) + paid) / previous - 1) > biggest_gap:
                clear = False
            cash += paid * held
            held *= factor or 1.0
            last = i
        if np.isfinite(closes.iloc[i]):
            previous = float(closes.iloc[i])
    return {"status": "ok" if clear else "review", "entry": entry, "exit": leaving, "dividends": cash, "shares": held,
            "gross": (leaving * held + cash) / entry - 1, "price_only": leaving * held / entry - 1,
            "actions": [a.to_dict() for a in inside]}

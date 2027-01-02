"""Figures for a group of finished trades. They say how much is known, not only how it went."""

from __future__ import annotations

import math
from collections import Counter

import numpy as np

from src.dashboard.terminal.quant import wilson

FEW = 30
# What one version of a rule must reach on new signals before a person may even consider trusting it. Each signal must be
# checked against NSE's files and have a fair comparison. The first mark was tightened on 2 January 2027, before any
# signal had ended: it counted signals without a comparison, and let one lucky month decide.
METHOD = 2
GATE = {"signals": 100, "months": 12, "largest_month": 0.25, "t": 3.0}


def clustered_t(values: np.ndarray, groups: list) -> float | None:
    """t of the mean, treating trades begun in the same month as one piece of evidence, because they move together."""
    names, place = np.unique(groups, return_inverse=True)
    if len(names) < 3:
        return None
    sums = np.bincount(place, values - values.mean())
    error = math.sqrt((sums ** 2).sum() * len(names) / (len(names) - 1)) / len(values)
    return float(values.mean() / error) if error > 0 else None


def summarise(trades: list[dict]) -> dict:
    """trades: dicts with net, r, ahead (net result minus the market's), sessions, reason, worst, best and month."""
    n = len(trades)
    if not n:
        return {"count": 0, "enough": False}

    def column(name: str) -> np.ndarray:
        return np.array([t[name] for t in trades if t[name] is not None], dtype=float)

    def mean(values: np.ndarray) -> float | None:
        return float(values.mean()) if len(values) else None

    net = column("net")
    won, lost = net[net > 0], net[net <= 0]
    low, high = wilson(len(won), n)
    known = [t for t in trades if t["ahead"] is not None]
    ahead = np.array([t["ahead"] for t in known])
    months = Counter(t["month"] for t in known)
    return {"count": n, "enough": n >= FEW, "compared": len(known), "compared_enough": len(known) >= FEW, "compared_months": len(months),
            "largest_month": max(months.values()) / len(known) if known else None, "won": len(won), "rate": len(won) / n, "rate_low": low, "rate_high": high, "average": mean(net), "median": float(np.median(net)),
            "average_win": mean(won), "average_loss": mean(lost), "profit_factor": float(won.sum() / -lost.sum()) if lost.sum() < 0 else None,
            "average_r": mean(column("r")), "ahead": mean(ahead), "t": clustered_t(ahead, [t["month"] for t in known]) if known else None,
            "months": len({t["month"] for t in trades}), "sessions": mean(column("sessions")), "best": float(net.max()), "worst": float(net.min()),
            "typical_low": mean(column("worst")), "typical_high": mean(column("best")), "reasons": dict(Counter(t["reason"] for t in trades).most_common())}


def gate(found: dict) -> list[dict]:
    """Progress towards the fixed pass mark. Only signals with a valid comparison count. Passing it only allows a person to review the rule."""
    t, ahead, count, months, largest = (found.get(k) for k in ("t", "ahead", "compared", "compared_months", "largest_month"))
    count, months = count or 0, months or 0
    return [{"name": "Checked signals with a fair comparison", "unit": "count", "now": count, "need": GATE["signals"], "passed": count >= GATE["signals"]},
            {"name": "Different months among them", "unit": "count", "now": months, "need": GATE["months"], "passed": months >= GATE["months"]},
            {"name": "Largest share from one month", "unit": "most", "now": largest, "need": GATE["largest_month"], "passed": largest is not None and largest <= GATE["largest_month"]},
            {"name": "Ahead of the average share after costs", "unit": "percent", "now": ahead, "need": 0, "passed": ahead is not None and ahead > 0},
            {"name": "Strength of evidence (t)", "unit": "t", "now": t, "need": GATE["t"], "passed": t is not None and t > GATE["t"]}]

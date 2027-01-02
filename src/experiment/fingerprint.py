"""
Fingerprint of the code that turns data into a verdict.

It is saved at registration, so a later edit to a calculation is caught even when DESIGN is unchanged.
Two things may change: tax rates can be added (never edited), and NSE's calendar can be extended.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import platform
import re
from dataclasses import asdict
from pathlib import Path

from src.risk.india_charges import RATE_TABLE

ROOT = Path(__file__).resolve().parents[2]
FILES = [
    "research/results_drift.py", "src/experiment/corporate_actions.py", "src/experiment/fingerprint.py",
    "src/experiment/journal.py", "src/experiment/nse_calendar.py", "src/experiment/results_drift.py",
    "src/experiment/upstox_prices.py", "src/risk/india_charges.py",
]
_RATES = re.compile(r"^RATE_TABLE = \[.*?^\]$", re.M | re.S)


def code_fingerprint(root: Path = ROOT) -> dict[str, str]:
    out = {}
    for name in FILES:
        text = (root / name).read_text(encoding="utf-8").replace("\r\n", "\n")
        if name.endswith("india_charges.py"):
            text, count = _RATES.subn("RATE_TABLE = ...", text)
            if count != 1:
                raise RuntimeError("RATE_TABLE was not found in india_charges.py")
        out[name] = hashlib.sha256(text.encode()).hexdigest()
    return out


def rate_rows() -> list:
    return [[start.isoformat(), asdict(rates)] for start, rates in RATE_TABLE]


def versions() -> dict[str, str]:
    return {"python": platform.python_version(), **{n: importlib.metadata.version(n) for n in ("numpy", "pandas", "scipy")}}

"""
Append-only record of every research trial, including failures.

The number of trials decides how good a result must be before it counts, so a
trial that is not logged makes every later result look better than it is.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

LOG = Path("research_log/experiments.jsonl")


def trial_id(family: str, params: dict) -> str:
    payload = json.dumps([family, params], sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()[:12]


def record(family: str, params: dict, metrics: dict, note: str = "", path: Path = LOG) -> str:
    """Append one trial. Re-running the same settings adds a line but not a new distinct trial."""
    path.parent.mkdir(parents=True, exist_ok=True)
    key = trial_id(family, params)
    row = {"id": key, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "family": family,
           "params": params, "metrics": metrics, "note": note}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, default=float) + "\n")
    return key


def read(path: Path = LOG) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def distinct_trials(family: str | None = None, path: Path = LOG) -> int:
    return len({row["id"] for row in read(path) if family is None or row["family"] == family})

"""
How often would the results experiment pass, if the true advantage were X?

    python research/results_drift_power.py             write research_log/results_drift_power.json
    python research/results_drift_power.py --check     rerun and compare with the saved file

Synthetic data only. Every simulated experiment goes through `checkpoints`, the same function the real
report uses: two counted seasons, then four, then eight, ending at the first final decision. Results depend on SEED and RUNS, not on the
number of processes.

Assumptions: 500 reporters a season in six result weeks. A 20-session return has 10% company noise.
"Together" adds a market-wide component that moves strong reactions in the same direction; its
weekly size is given, and neighbouring weeks share three quarters of it because holding periods overlap.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm, t as student_t

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.experiment import results_drift as drift
from src.experiment.fingerprint import code_fingerprint, versions

OUT = ROOT / "research_log" / "results_drift_power.json"
SEED, CHUNK = 20270102, 100
REPORTERS, NOISE, COST, STRESS = 500, 0.10, 0.0055, 0.0085
WEEKS = [0.06, 0.14, 0.20, 0.22, 0.20, 0.18]  # share of companies reporting in each week
DEFAULT = {"net": 0.0, "together": 0.012, "between": 0.0, "fat_tails": False, "strong": 0.20, "only_first": False, "runs": 1000}
# net: true advantage after costs. between: how much it varies from season to season.
SCENARIOS = {
    "no edge before costs": {"net": -COST, "runs": 2000},
    "no edge after costs": {"runs": 2000},
    "no edge after costs, strong stocks independent": {"together": 0.0, "runs": 2000},
    "no edge after costs, strong stocks move together a lot": {"together": 0.020, "runs": 2000},
    "no edge after costs, edge varies 2% by season": {"between": 0.02, "runs": 2000},
    "no edge after costs, fat tails": {"fat_tails": True, "runs": 2000},
    "+8% in the first season only": {"net": 0.08, "only_first": True},
    "+1%": {"net": 0.01},
    "+2%": {"net": 0.02},
    "+3%": {"net": 0.03},
    "+4%": {"net": 0.04},
    "+2%, strong stocks independent": {"net": 0.02, "together": 0.0},
    "+2%, edge varies 2% by season": {"net": 0.02, "between": 0.02},
    "+3%, only 9% of reactions strong": {"net": 0.03, "strong": 0.09},
    "+3%, only 6% of reactions strong": {"net": 0.03, "strong": 0.06},
}


def season(rng: np.random.Generator, number: int, case: dict) -> pd.DataFrame:
    week = rng.choice(len(WEEKS), REPORTERS, p=WEEKS)
    reaction = rng.normal(size=REPORTERS)
    strong = reaction >= norm.ppf(1 - case["strong"])
    shocks = rng.normal(0, case["together"] / 2, len(WEEKS) + 3)
    shared = np.array([shocks[w:w + 4].sum() for w in range(len(WEEKS))])
    noise = student_t.rvs(3, size=REPORTERS, random_state=rng) / np.sqrt(3) if case["fat_tails"] else rng.normal(size=REPORTERS)
    edge = COST + rng.normal(case["net"], case["between"]) if not case["only_first"] or number == 0 else 0.0
    gross = NOISE * noise + shared[week] * reaction + edge * strong
    return pd.DataFrame({"season": str(number), "week": [f"{number}-{w}" for w in week], "C": strong, "gross": gross,
                         "price_only": gross, "delayed_gross": gross, "net": gross - COST, "stressed_net": gross - STRESS})


def chunk(task: tuple[int, int, dict]) -> Counter:
    scenario, number, case = task
    rng, out = np.random.default_rng([SEED, scenario, number]), Counter()
    middle = drift.DESIGN["decision_seasons"][0]
    for _ in range(CHUNK):
        seasons = [season(rng, s, case) for s in range(drift.DESIGN["maximum_seasons"])]
        finished = [(str(n), not drift.evidence_problems(s, 1)) for n, s in enumerate(seasons)]
        points = {p["checkpoint"]: p for p in drift.checkpoints(pd.concat(seasons, ignore_index=True), finished)}
        at_middle = points.get(str(middle), {"decision": ""})
        counted = [s for s, (_, enough) in zip(seasons, finished) if enough]
        if len(counted) >= middle:  # also when stopped earlier, so the check of the range isn't a selected sample
            four = pd.concat(counted[:middle], ignore_index=True) if "primary" not in at_middle else None
            primary = at_middle["primary"] if four is None else drift.advantage(four, four["C"])
            out["judged"] += 1
            out["covered"] += primary["low"] <= case["net"] <= primary["high"]
        last = list(points.values())[-1]
        out["stopped_early"] += last["checkpoint"] == str(drift.DESIGN["futility_seasons"])
        out["pass_middle"] += at_middle["decision"].startswith("pass")
        out["fail_middle"] += at_middle["decision"].startswith("fail")
        out["pass_any"] += last["decision"].startswith("pass")
        out["thin"] += last["checkpoint"] == "maximum"
    return out


def simulate(workers: int) -> dict:
    cases = {name: {**DEFAULT, **change} for name, change in SCENARIOS.items()}
    tasks = [(i, n, case) for i, case in enumerate(cases.values()) for n in range(case["runs"] // CHUNK)]
    totals = [Counter() for _ in cases]
    with ProcessPoolExecutor(workers) as pool:
        for (i, _, _), part in zip(tasks, pool.map(chunk, tasks)):
            totals[i].update(part)
    results = {}
    for (name, case), total in zip(cases.items(), totals):
        rate = lambda key: round(total[key] / case["runs"], 4)
        results[name] = {
            "assumptions": case, "stopped_after_2": rate("stopped_early"), "pass_at_4": rate("pass_middle"),
            "fail_at_4": rate("fail_middle"), "insufficient_evidence": rate("thin"), "pass_by_8": rate("pass_any"),
            "range_holds_truth_at_4": round(total["covered"] / total["judged"], 4) if total["judged"] and not case["only_first"] else None}
    return {"seed": SEED, "reporters": REPORTERS, "company_noise": NOISE, "cost": COST, "double_slippage_cost": STRESS,
            "design": json.loads(json.dumps(drift.DESIGN)), "code": code_fingerprint(), "versions": versions(), "results": results}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    found = simulate(args.workers)
    if args.check:
        saved = json.loads(OUT.read_text(encoding="utf-8"))
        same = all(saved[key] == found[key] for key in ("design", "code", "results"))
        raise SystemExit(0 if same else "Different from the saved file")
    OUT.write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8", newline="\n")
    for name, row in found["results"].items():
        print(f"{name:58}", {k: v for k, v in row.items() if k != "assumptions"})


if __name__ == "__main__":
    main()

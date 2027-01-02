"""
Does the quant terminal's signal work across shares? Run: python research/console_signal.py

Rules fixed before looking: each week, compare the next five sessions of shares marked BUY (and SELL) with all
shares then among the 500 most traded, including ones that later disappeared. It passes only if BUY beats the
group by more than the cost of a round trip, with t above 3.5, because over 100 rules were tried before it.
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.dashboard.terminal import quant  # noqa: E402
from src.dashboard.terminal.nse import Nse  # noqa: E402
from src.experiment.results_drift import DESIGN  # noqa: E402
from src.research import experiment_log  # noqa: E402

OUT = Path("research_log/console_signal.json")


def one(item: tuple[str, pd.DataFrame]) -> pd.DataFrame | None:
    company, bars = item
    try:
        side = quant.signal_history(quant.features(bars, quant.MIN_SIGNAL))
    except ValueError:
        return None
    return pd.DataFrame({"company": company, "side": side["side"].where(side["score"].notna()), "later": quant.after(bars, quant.HOLD).reindex(side.index)}).dropna()


def main() -> None:
    loaded = Nse().load()
    frame = loaded["frame"]
    turnover = frame.pivot(columns="company", values="turnover").fillna(0.0)
    listed = turnover.rolling(DESIGN["turnover_sessions"]).median().rank(axis=1, ascending=False, method="first") <= DESIGN["universe_size"]
    jobs = []
    for company in listed.columns[listed.any()]:
        f = loaded["by_company"][company]
        f = f[(f[["open", "high", "low", "close"]] > 0).all(axis=1)]
        jobs.append((company, f[["open", "high", "low", "close", "volume"]].rename(columns=str.capitalize)))
    with ProcessPoolExecutor(5) as pool:
        rows = pd.concat([r for r in pool.map(one, jobs, chunksize=12) if r is not None])
    rows["listed"] = listed.stack().reindex(pd.MultiIndex.from_arrays([rows.index, rows["company"]])).to_numpy()
    rows = rows[rows["listed"].eq(True) & (rows["later"].abs() < 0.6)]
    days = np.sort(rows.index.unique())[::quant.HOLD]
    weekly = rows[rows.index.isin(days)]
    group = weekly.groupby(level=0)["later"].mean()
    cost, out = quant.round_trip(loaded["date"]), {}
    for name, code in (("BUY", 1), ("SELL", -1)):
        mine = weekly[weekly["side"] == code]
        gap = (mine.groupby(level=0)["later"].mean() - group).dropna()
        out[name] = {"signals": len(mine), "weeks": len(gap), "rose": float((mine["later"] > 0).mean()), "all_rose": float((weekly["later"] > 0).mean()),
                     "ahead": float(gap.mean()), "t": float(gap.mean() / (gap.std(ddof=1) / np.sqrt(len(gap))))}
    passed = out["BUY"]["ahead"] > cost and out["BUY"]["t"] > 3.5
    result = {"from": str(days[0])[:10], "to": str(days[-1])[:10], "companies": int(weekly["company"].nunique()), "sessions": quant.HOLD, "round_trip_cost": cost, "passed": bool(passed), **out}
    OUT.write_text(json.dumps(result, indent=2), encoding="utf-8")
    experiment_log.record("console_signal", {"rule": "factor model, daily", "holding": quant.HOLD, "universe": DESIGN["universe_size"]},
                          {"n": out["BUY"]["signals"], "hit": out["BUY"]["rose"], "vs_broad": out["BUY"]["ahead"], "t_vs_broad": out["BUY"]["t"]}, "BUY signals, 5 sessions")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

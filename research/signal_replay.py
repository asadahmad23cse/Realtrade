"""
Replays the signal rules over the saved NSE prices. Run: python research/signal_replay.py

These years were already used by earlier tests, so the replay can reject a rule but never approve it. Only signals
recorded before they play out can do that. Companies that later disappeared are included.
"""

from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.dashboard.terminal.nse import prepare  # noqa: E402
from src.data import nse_actions, nse_history  # noqa: E402
from src.desk import measure, prices, rules, simulate  # noqa: E402
from src.research import experiment_log  # noqa: E402

OUT = Path("research_log/signal_replay.json")
YEARS, FAMILY, SILENT = range(2012, 2027), "signal_replay", 10
NEED_T = 3.0


def load(years=YEARS) -> dict[str, pd.DataFrame]:
    raw = nse_history.load(years)
    raw = raw[raw["isin"].astype(str).str.startswith("INE")]
    frame = prepare(raw, nse_actions.load(years))
    ever = prices.most_traded(frame.pivot(columns="company", values="turnover"), rules.SIZE).any()
    return prices.wide(frame[frame["company"].isin(ever.index[ever])])


def trades(panel: dict[str, pd.DataFrame]) -> tuple[dict[str, list[dict]], dict]:
    close = panel["close"]
    eligible = prices.most_traded(panel["turnover"], rules.SIZE) & close.notna()
    clean = panel["suspect"].fillna(0).rolling(rules.HISTORY, min_periods=1).max() == 0
    month = pd.Series(close.index.to_period("M"), close.index)
    found = rules.find(panel, eligible & clean, month != month.shift(-1))
    group = eligible.to_numpy()
    table = {n: panel[n].to_numpy() for n in ("open", "high", "low", "close", "dividend", "suspect")}
    column, out, left_out = {c: i for i, c in enumerate(close.columns)}, defaultdict(list), defaultdict(int)
    filled = close.ffill().to_numpy()
    for day, stamp in enumerate(close.index[:-1]):
        for plan in rules.on_day(found, stamp):
            i, name = column[plan["symbol"]], plan["strategy"]
            start = day + 1
            entry, _ = simulate.enter([table[n][start, i] for n in prices.PRICES], plan["stop"], plan["limit"])
            if entry is None:
                left_out[f"{name}: not bought"] += 1
                continue
            until = min(start + plan["hold"] + 30, len(close))
            bars = np.column_stack([table[n][start:until, i] for n in (*prices.PRICES, "dividend")])
            end = simulate.follow(bars, entry, plan["stop"], plan["target"], plan["hold"])
            if not end["closed"]:
                if until < len(close) or np.isnan(bars[-SILENT:, 3]).all():
                    end |= {"reason": "gone", "row": len(bars) - 1, "at_open": False}  # stopped trading: sold at the last price seen
                else:
                    left_out[f"{name}: still open"] += 1
                    continue
            last = start + end["row"]
            if np.nansum(table["suspect"][start:last + 1, i]) > 0:
                left_out[f"{name}: demerger or unclear split"] += 1
                continue
            result = simulate.percent_result(entry, end["price"], end["dividends"], close.index[last].date())
            finish = table["open"][last] if end["at_open"] else filled[last]
            with np.errstate(invalid="ignore"):
                market = float(np.nanmean(np.where(group[day], finish / table["open"][start] - 1, np.nan)))
            out[name].append({"net": result["net"], "r": result["net"] / (1 - plan["stop"] / entry), "ahead": result["net"] - market, "sessions": end["sessions"], "reason": end["reason"],
                              "worst": end["worst"], "best": end["best"], "month": str(close.index[start].to_period("M")), "year": close.index[start].year})
    return out, dict(left_out)


def main() -> None:
    plan = {"rules": [rules.definition(s) for s in rules.STRATEGIES.values()], "period": "2013-2026",
            "pass_mark": f"ahead of the average of the 500 most traded shares after costs, with month-clustered t above {NEED_T}, and ahead in both halves", "can_approve": False}
    plan = json.loads(json.dumps(plan))
    if not any(r["params"] == plan for r in experiment_log.read() if r["family"] == FAMILY):
        experiment_log.record(FAMILY, plan, {}, "plan")
    began = time.time()
    panel = load()
    print(f"Loaded {panel['close'].shape[1]} companies in {time.time() - began:.0f} s", flush=True)
    found, left_out = trades(panel)
    saved = {"made": str(pd.Timestamp.now().date()), "from": "2013", "to": str(panel["close"].index[-1].date()), "rules_version": rules.VERSION, "left_out": left_out, "strategies": {}}
    for name, rows in found.items():
        both = {"all": measure.summarise(rows), "to_2019": measure.summarise([r for r in rows if r["year"] <= 2019]), "from_2020": measure.summarise([r for r in rows if r["year"] > 2019]),
                "years": {str(y): {k: v for k, v in measure.summarise([r for r in rows if r["year"] == y]).items() if k in ("count", "average", "ahead", "rate")} for y in sorted({r["year"] for r in rows})}}
        a = both["all"]
        both["passed"] = bool(a["ahead"] > 0 and (a["t"] or 0) > NEED_T and both["to_2019"]["ahead"] > 0 and both["from_2020"]["ahead"] > 0)
        saved["strategies"][name] = both
        metrics = {"n": a["count"], "average": a["average"], "ahead": a["ahead"], "t": a["t"], "ahead_to_2019": both["to_2019"]["ahead"], "ahead_from_2020": both["from_2020"]["ahead"]}
        experiment_log.record(FAMILY, {"rule": name, "version": rules.VERSION, "period": "2013-2026"}, metrics, "final")
        print(f"{name:9} n {a['count']:6} won {a['rate']:.0%} average {a['average']:+.2%} R {a['average_r']:+.2f} ahead {a['ahead']:+.2%} t {a['t']:.1f} "
              f"halves {both['to_2019']['ahead']:+.2%} {both['from_2020']['ahead']:+.2%} days {a['sessions']:.0f} {a['reasons']}")
    print(left_out)
    OUT.write_text(json.dumps(saved, indent=1, default=float) + "\n", encoding="utf-8", newline="\n")
    print(f"Finished in {time.time() - began:.0f} s")


if __name__ == "__main__":
    main()

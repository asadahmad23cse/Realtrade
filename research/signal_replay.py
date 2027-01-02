"""
Replays the signal rules over the saved NSE prices. Run: python research/signal_replay.py

These years were already used by earlier tests, so the replay can reject a rule but never approve it. Only signals
recorded before they play out can do that. Companies that later disappeared are included.

Run 2 (2 January 2027) uses the same rules and pass mark with a corrected measurement: the average share now earns its
dividends too, and smaller errors are gone. They are listed in docs/signals.md. Run 1 stays in the research log.
"""

from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.dashboard.terminal.nse import prepare  # noqa: E402
from src.data import nse_actions, nse_history  # noqa: E402
from src.desk import measure, prices, rules  # noqa: E402
from src.desk.history import History  # noqa: E402
from src.research import experiment_log  # noqa: E402

OUT = Path("research_log/signal_replay.json")
YEARS, FAMILY = range(2012, 2027), "signal_replay"
NEED_T = 3.0


def load(years=YEARS) -> dict[str, pd.DataFrame]:
    raw = nse_history.load(years)
    raw = raw[raw["isin"].astype(str).str.startswith("INE")]
    frame = prepare(raw, nse_actions.load(years))
    del raw
    frame = frame[["company", "series", "open", "high", "low", "close", "volume", "turnover", "dividend", "suspect", "split"]]
    ever = prices.most_traded(frame.pivot(columns="company", values="turnover"), rules.SIZE).any()
    return prices.wide(frame[frame["company"].isin(ever.index[ever])])


def trades(past: History) -> tuple[dict[str, list[dict]], dict]:
    out, left_out = defaultdict(list), defaultdict(int)
    for day, stamp in enumerate(past.days[:-1]):
        for plan in rules.on_day(past.found, stamp):
            what, result = past.play(past.column[plan["symbol"]], day, plan["stop"], plan["target"], plan["limit"], plan["hold"])
            if what != "trade":
                left_out[f"{plan['strategy']}: {what}"] += 1
                continue
            out[plan["strategy"]].append({**result, "year": int(result["entry_day"][:4])})
    return out, dict(left_out)


def main() -> None:
    plan = {"rules": [rules.definition(s) for s in rules.STRATEGIES.values()], "period": "2013-2026", "method": measure.METHOD,
            "pass_mark": f"ahead of the average of the 500 most traded shares after costs, with month-clustered t above {NEED_T}, and ahead in both halves", "can_approve": False}
    plan = json.loads(json.dumps(plan))
    if not any(r["params"] == plan for r in experiment_log.read() if r["family"] == FAMILY):
        experiment_log.record(FAMILY, plan, {}, "plan")
    began = time.time()
    past = History(load())
    print(f"Loaded {len(past.column)} companies in {time.time() - began:.0f} s", flush=True)
    found, left_out = trades(past)
    saved = {"made": str(pd.Timestamp.now().date()), "from": "2013", "to": str(past.days[-1].date()), "method": measure.METHOD, "rules": {s.id: rules.definition(s) for s in rules.STRATEGIES.values()}, "left_out": left_out, "strategies": {}}
    for name, rows in found.items():
        both = {"all": measure.summarise(rows), "to_2019": measure.summarise([r for r in rows if r["year"] <= 2019]), "from_2020": measure.summarise([r for r in rows if r["year"] > 2019]),
                "years": {str(y): {k: v for k, v in measure.summarise([r for r in rows if r["year"] == y]).items() if k in ("count", "average", "ahead", "rate")} for y in sorted({r["year"] for r in rows})}}
        a = both["all"]
        both["before_correction"] = {"dividends_ignored": float(pd.Series([r["net"] - r["market_prices_only"] for r in rows if r["market_prices_only"] is not None]).mean())}
        both["passed"] = bool(a["ahead"] > 0 and (a["t"] or 0) > NEED_T and both["to_2019"]["ahead"] > 0 and both["from_2020"]["ahead"] > 0)
        saved["strategies"][name] = both
        metrics = {"n": a["count"], "average": a["average"], "ahead": a["ahead"], "t": a["t"], "compared": a["compared"], "ahead_to_2019": both["to_2019"]["ahead"], "ahead_from_2020": both["from_2020"]["ahead"]}
        experiment_log.record(FAMILY, {"rule": name, "version": rules.STRATEGIES[name].version, "period": "2013-2026", "method": measure.METHOD}, metrics, "final")
        print(f"{name:9} n {a['count']:6} won {a['rate']:.0%} average {a['average']:+.2%} R {a['average_r']:+.2f} ahead {a['ahead']:+.3%} (without the average's dividends {both['before_correction']['dividends_ignored']:+.3%}) t {a['t']:.2f} "
              f"halves {both['to_2019']['ahead']:+.2%} {both['from_2020']['ahead']:+.2%} days {a['sessions']:.0f} {a['reasons']}")
    print(left_out)
    OUT.write_text(json.dumps(saved, indent=1, default=float) + "\n", encoding="utf-8", newline="\n")
    print(f"Finished in {time.time() - began:.0f} s")


if __name__ == "__main__":
    main()

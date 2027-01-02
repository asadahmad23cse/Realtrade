"""
What the recorded trials show, worked out from the records each time. No verdict is typed in by hand.

A study is checked only by the rule in RULES. `planned` says whether that pass mark was written down before the result
was seen; otherwise it was chosen for this summary and can only reject, never approve.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from statistics import NormalDist

from src.research import experiment_log

MARKET_TEST = Path("research_log/console_signal.json")  # written by research/console_signal.py
TITLES = {"india_selection": "Indian share selection rules", "india_selection_plan": "Plan for the share selection test",
          "model_scope": "One model per share or one shared model", "console_signal": "Quant terminal signal, all shares",
          "signal_replay": "Automatic signal rules on old prices",
          "btc_single_input": "Bitcoin inputs, one at a time", "btc_walk_forward": "Bitcoin models, walk-forward"}
LABELS = {"plan": "Plan", "failed": "Failed", "passed": "Passed", "pattern": "Pattern only", "unfinished": "Not finished", "unverified": "Can't verify",
          "unjudged": "No pass mark"}


def _name(row: dict, key: str) -> str:
    return str(row["params"][key]).replace("_", " ")


def india_selection(rows: list[dict], everything: list[dict]) -> tuple[str, str, bool]:
    plans = [r for r in everything if r["family"] == "india_selection_plan"]
    final = [r for r in rows if r["note"] == "final"]
    if not plans or not final:
        return "unfinished", "Needs a written plan and the final years.", False
    if max(r["at"] for r in plans) > min(r["at"] for r in final):
        return "unverified", "The plan is dated after the final years were opened.", False
    mine = {r["params"]["rule"]: r["metrics"] for r in final}
    primary = plans[-1]["params"]["primary"]
    if missing := [n for n in primary if n not in mine]:
        return "unfinished", f"No final result for {', '.join(missing)}.", True
    won = [n for n in primary if mine[n]["vs_broad"] > 0 and mine[n]["t_vs_broad"] > 2 and mine[n]["t_vs_fund"] > 0]
    best = max(primary, key=lambda n: mine[n]["t_vs_broad"])
    return ("passed" if won else "failed"), (f"{len(won)} of {len(primary)} planned rules beat both benchmarks in 2020-2026. Strongest: {best.replace('_', ' ')}, "
                                             f"{mine[best]['vs_broad']:+.1%} a year against all shares, t {mine[best]['t_vs_broad']:.1f} (more than 2 needed)."), True


def model_scope(rows: list[dict], everything: list[dict]) -> tuple[str, str, bool]:
    final = [r for r in rows if r["note"].startswith("final")]
    if not final:
        return "unfinished", "The final years haven't been run.", False
    best = max(final, key=lambda r: r["metrics"]["t"])
    good = best["metrics"]["t"] > 2
    return ("pattern" if good else "failed"), (f"In the final years the steadiest of {len(final)} models was {_name(best, 'model')}, t {best['metrics']['t']:.1f} "
                                                "(more than 2 needed)."), False


def console_signal(rows: list[dict], everything: list[dict]) -> tuple[str, str, bool]:
    try:
        saved = json.loads(MARKET_TEST.read_text(encoding="utf-8"))
        buy, cost = saved["BUY"], saved["round_trip_cost"]
        logged = rows[-1]["metrics"]
        good = buy["ahead"] > cost and buy["t"] > 3.5
        same = math.isclose(buy["ahead"], logged["vs_broad"]) and math.isclose(buy["t"], logged["t_vs_broad"]) and buy["signals"] == logged["n"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        return "unverified", f"The saved result can't be read ({type(error).__name__}).", True
    if not same or good != saved["passed"]:
        return "unverified", "The saved result and the trial log disagree.", True
    return ("passed" if good else "failed"), (f"Across {saved['companies']} shares, BUY did {buy['ahead']:+.2%} a week against the group, t {buy['t']:.1f}. "
                                              f"It needed more than {cost:.2%} and t above 3.5."), True


def btc_single_input(rows: list[dict], everything: list[dict]) -> tuple[str, str, bool]:
    horizons = len({r["params"]["horizon"] for r in rows})  # the recorded p is corrected within one horizon only
    found = [r for r in rows if r["metrics"]["p_adjusted"] * horizons < 0.05]
    if not found:
        return "failed", f"None of {len(rows)} tests stayed significant after counting them all.", False
    names = ", ".join(f"{_name(r, 'input')} (next {r['params']['horizon']}, correlation {r['metrics']['ic']:+.3f})" for r in found)
    return "pattern", f"{len(found)} of {len(rows)} tests stayed significant: {names}. A correlation isn't a trading rule; costs aren't included.", False


def btc_walk_forward(rows: list[dict], everything: list[dict]) -> tuple[str, str, bool]:
    need = NormalDist().inv_cdf(1 - 0.05 / len(rows))
    gained, best = [r for r in rows if r["metrics"]["net_sharpe"] > 0], max(rows, key=lambda r: r["metrics"]["net_t"])
    good = best["metrics"]["net_t"] > need
    return ("pattern" if good else "failed"), (f"{len(gained)} of {len(rows)} runs ended above zero after costs, but the strongest has t {best['metrics']['net_t']:.1f} "
                                                f"(more than {need:.1f} needed for {len(rows)} runs)." if not good else
                                                f"The strongest run has t {best['metrics']['net_t']:.1f} after costs. It needs its own planned test."), False


def signal_replay(rows: list[dict], everything: list[dict]) -> tuple[str, str, bool]:
    """These years were used before, so even a rule that does well here is only a pattern. Each rule counts by its newest run."""
    final = {r["params"]["rule"]: r["metrics"] for r in rows if r["note"] == "final"}
    if not final:
        return "unfinished", "No final result.", False
    good = [n for n, m in final.items() if m["ahead"] > 0 and m["t"] > 3 and m["ahead_to_2019"] > 0 and m["ahead_from_2020"] > 0]
    best = max(final, key=lambda n: final[n]["t"])
    return ("pattern" if good else "failed"), (f"{len(good)} of {len(final)} rules beat the average share after costs in 2013-2026. Strongest: {best}, {final[best]['ahead']:+.2%} a trade, "
                                                f"t {final[best]['t']:.1f} (more than 3 needed). Only new signals can prove a rule."), False


RULES = {"signal_replay": signal_replay, "india_selection": india_selection, "model_scope": model_scope, "console_signal": console_signal,
         "btc_single_input": btc_single_input, "btc_walk_forward": btc_walk_forward}


def is_plan(row: dict) -> bool:
    return not row["metrics"]


def summary(rows: list[dict]) -> dict:
    """Studies in the order they began. A repeat of the same settings and period counts once, by its newest record."""
    altered = [r["id"] for r in rows if r["id"] != experiment_log.trial_id(r["family"], r["params"])]
    studies = []
    for family in dict.fromkeys(r["family"] for r in rows):
        mine = [r for r in rows if r["family"] == family]
        latest = list({(r["id"], r["note"]): r for r in mine}.values())
        if all(map(is_plan, mine)):
            state, text, planned = "plan", "Written before its test was opened. It isn't a result.", True
        elif any(r["id"] in altered for r in mine):
            state, text, planned = "unverified", "A record's settings don't match its fingerprint.", False
        elif family not in RULES:
            state, text, planned = "unjudged", "No pass mark is written for this study.", False
        else:
            try:
                state, text, planned = RULES[family]([r for r in latest if not is_plan(r)], rows)
            except (KeyError, TypeError, ValueError) as error:
                state, text, planned = "unverified", f"A result is incomplete ({type(error).__name__}: {error}).", False
        if state == "passed" and not planned:
            state = "pattern"
        studies.append({"id": family, "title": TITLES.get(family, family), "state": state, "verdict": LABELS[state], "text": text, "planned": planned,
                        "trials": 0 if state == "plan" else sum(not is_plan(r) for r in latest), "repeats": len(mine) - len(latest), "at": mine[-1]["at"], "rows": latest})
    return {"records": len(rows), "plans": sum(map(is_plan, rows)), "trials": sum(s["trials"] for s in studies), "repeats": sum(s["repeats"] for s in studies),
            "passed": [s["title"] for s in studies if s["state"] == "passed"], "families": studies}

"""
Does a concentrated or specialised watchlist beat owning the broad market?

    python research/india_selection.py           # development years only
    python research/india_selection.py --final   # adds the untouched final years

Needs data/research/india_panel.pkl (see research/build_data.py).
"""

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

from src.research import experiment_log
from src.research.india_strategies import rules
from src.research.portfolio_backtest import newey_west_t, run, summarise
from src.research.validation import ResearchValidator

COST = 0.0025  # per side: securities tax 0.10%, other charges ~0.02%, spread and slippage ~0.13%
SPLIT = "2020-01-01"  # everything before is development, everything after is final
PANEL = ROOT / "data/research/india_panel.pkl"


def one(name: str) -> tuple[str, dict[str, pd.Series]]:
    panel = pd.read_pickle(PANEL)
    weights = rules(panel)[name]()
    first = weights.dropna(how="all").index[0]
    cut = {k: v.loc[first:] for k, v in panel.items()}
    weights = weights.loc[first:]
    out = {}
    for label, cost, lost in (("net", COST, -0.3), ("cheap", 0.0015, -0.3), ("dear", 0.004, -0.3), ("wipeout", COST, -1.0)):
        result = run(weights, cut["overnight"], cut["ret"], cost, delist_return=lost)
        out[label] = result.net
        if label == "net":
            out["turnover"], out["delisted"] = result.turnover, pd.Series([result.delisted])
    return name, out


def index_fund() -> pd.Series:
    import yfinance as yf
    price = yf.download("NIFTYBEES.NS", start="2012-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    ret = price.pct_change()
    return ret.where(ret.abs() < 0.2)


def table(results: dict, fund: pd.Series, start: str | None, end: str | None, trials: int) -> pd.DataFrame:
    base, rows = results["broad_equal_weight"]["net"].loc[start:end], {}
    own = fund.reindex(base.index).fillna(0.0)
    for name, out in results.items():
        net = out["net"].loc[start:end]
        stats, extra = summarise(net), net - base
        dsr = ResearchValidator.deflated_sharpe(
            summarise(extra).get("sharpe", 0.0), trials, len(extra), float(extra.skew() or 0), float(extra.kurt() + 3 or 3)
        ) if name != "broad_equal_weight" else {"p_value": np.nan}
        rows[name] = {
            "annual": stats["annual_return"], "sharpe": stats["sharpe"], "max_dd": stats["max_drawdown"],
            "turnover_x": out["turnover"].loc[start:end].mean() * 252 / 2,
            "vs_broad": stats["annual_return"] - summarise(base)["annual_return"],
            "t_vs_broad": newey_west_t(extra), "luck_p": dsr["p_value"],
            "t_vs_fund": newey_west_t(net - own),
            "annual_cheap": summarise(out["cheap"].loc[start:end])["annual_return"],
            "annual_dear": summarise(out["dear"].loc[start:end])["annual_return"],
            "annual_wipeout": summarise(out["wipeout"].loc[start:end])["annual_return"],
        }
    stats = summarise(own)
    rows["NIFTY 50 fund"] = {"annual": stats["annual_return"], "sharpe": stats["sharpe"], "max_dd": stats["max_drawdown"],
                             "vs_broad": stats["annual_return"] - summarise(base)["annual_return"], "t_vs_broad": newey_west_t(own - base)}
    return pd.DataFrame(rows).T


if __name__ == "__main__":
    names = list(rules(pd.read_pickle(PANEL)))
    with ProcessPoolExecutor(3) as pool:
        results = dict(pool.map(one, names))
    fund = index_fund()
    pd.set_option("display.width", 220)
    periods = [("development", None, "2019-12-31")] + ([("final", SPLIT, None)] if "--final" in sys.argv else [])
    for label, start, end in periods:
        frame = table(results, fund, start, end, len(names) - 1)
        print(f"\n== {label}: {results[names[0]]['net'].loc[start:end].index[0].date()} to {results[names[0]]['net'].loc[start:end].index[-1].date()}")
        print(frame.astype(float).round(3).to_string())
        for name in names:
            experiment_log.record("india_selection", {"rule": name, "universe": 200, "cost": COST},
                                  {k: float(v) for k, v in frame.loc[name].items() if pd.notna(v)}, note=label)
    print("\nholdings that stopped trading:", {n: int(r["delisted"].iloc[0]) for n, r in results.items()})

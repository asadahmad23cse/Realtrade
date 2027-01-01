"""
Should each stock have its own model, or should all stocks share one?

Every model gets the same features and is judged on the same stock-months, all
predicted walk-forward: train on the previous 4 years, leave a 25-session gap so
no training target overlaps the test year, predict the next year.

    python research/model_scope.py            # development years
    python research/model_scope.py --final    # adds the untouched final years
"""

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

from src.research import experiment_log
from src.research.india_panel import month_ends
from src.research.india_strategies import _growth, _volatility, _zscore, eligible
from src.research.portfolio_backtest import newey_west_t

HORIZON, GAP, TRAIN_DAYS = 21, 25, 4 * 252
PANEL = ROOT / "data/research/india_panel.pkl"


def dataset(panel) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Long table of features and next-month excess return (from the next day's close, so it is tradable)."""
    ret, universe = panel["ret"], eligible(panel)
    vol, volume = _volatility(ret), panel["turnover"]
    raw = {
        "ret_5": _growth(ret, 5), "ret_21": _growth(ret, 21), "mom_126": _growth(ret, 126, 21) / vol,
        "mom_252": _growth(ret, 252, 21) / vol, "vol": vol, "vol_change": _volatility(ret, 21) / vol,
        "volume_change": np.log(volume.rolling(21, min_periods=10).mean() / volume.rolling(252, min_periods=120).mean()),
    }
    level = np.log1p(ret.fillna(0.0).clip(lower=-0.95)).cumsum()
    raw["high_gap"] = level - level.rolling(252).max()
    features = {name: _zscore(frame, universe) for name, frame in raw.items()}
    ahead = _growth(ret, HORIZON).shift(-HORIZON - 1).where(universe)
    target = ahead.sub(ahead.mean(axis=1), axis=0).clip(-0.5, 0.5)
    table = pd.concat({**{k: v.stack(future_stack=True) for k, v in features.items()}, "y": target.stack(future_stack=True)}, axis=1)
    table.index.names = ["date", "stock"]
    return table.dropna(subset=list(features)), ret


def ridge(x: np.ndarray, y: np.ndarray, strength: float) -> np.ndarray:
    """Coefficients with intercept; `strength` is in units of observations."""
    design = np.column_stack([np.ones(len(x)), x])
    penalty = np.eye(design.shape[1]) * strength
    penalty[0, 0] = 1e-6
    return np.linalg.solve(design.T @ design + penalty, design.T @ y)


def predict(coef: np.ndarray, x: np.ndarray) -> np.ndarray:
    return coef[0] + x @ coef[1:]


def clusters(ret: pd.DataFrame, stocks: list[str], count: int = 12) -> dict[str, int]:
    """Groups of stocks that moved together in the training window: sectors without using today's labels."""
    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import squareform
    r = ret[stocks].fillna(0.0)
    corr = r.sub(r.mean(axis=1), axis=0).corr().fillna(0.0).to_numpy()
    distance = np.sqrt(np.clip((1 - corr) / 2, 0, 1))
    np.fill_diagonal(distance, 0.0)
    return dict(zip(stocks, fcluster(linkage(squareform(distance, checks=False), "ward"), count, "maxclust")))


def one_year(args) -> pd.DataFrame:
    path, year = args
    import lightgbm as lgb
    table, ret = pd.read_pickle(path)
    days = ret.index
    names = [c for c in table.columns if c != "y"]
    start = days.searchsorted(pd.Timestamp(year, 1, 1))
    window = days[max(0, start - GAP - TRAIN_DAYS): start - GAP][::5]  # weekly samples
    at = table.index.get_level_values("date")
    train = table[at.isin(window)].dropna()
    ends = month_ends(days)
    test = table[at.isin(ends[ends.year == year])].dropna(subset=["y"]).copy()
    if len(train) < 3000 or test.empty:
        return pd.DataFrame()
    x, y, tx = train[names].to_numpy(), train["y"].to_numpy(), test[names].to_numpy()
    shared = ridge(x, y, 100)
    test["shared_linear"] = predict(shared, tx)
    booster = lgb.LGBMRegressor(n_estimators=200, learning_rate=0.03, num_leaves=15, min_child_samples=400,
                                subsample=0.7, subsample_freq=1, colsample_bytree=0.7, n_jobs=2, verbose=-1, random_state=0)
    test["shared_trees"] = booster.fit(x, y).predict(tx)
    left = y - predict(shared, x)
    who, test_who = train.index.get_level_values("stock"), test.index.get_level_values("stock")
    group = clusters(ret.loc[window[0]: window[-1]], sorted(set(who)))
    for column in ("own_model", "sector_model", "shared_plus_own"):
        test[column] = np.nan
    train_rows = pd.Series(np.arange(len(train))).groupby(np.asarray(who)).indices
    for stock in set(test_who) & set(train_rows):
        rows, here = train_rows[stock], np.asarray(test_who == stock)
        if len(rows) < 100:
            continue
        test.loc[here, "own_model"] = predict(ridge(x[rows], y[rows], 20), tx[here])
        test.loc[here, "shared_plus_own"] = test.loc[here, "shared_linear"] + predict(ridge(x[rows], left[rows], 200), tx[here])
    train_group, test_group = np.array([group[s] for s in who]), np.array([group.get(s, -1) for s in test_who])
    for g in set(test_group) - {-1}:
        rows, here = train_group == g, test_group == g
        if rows.sum() >= 300:
            test.loc[here, "sector_model"] = predict(ridge(x[rows], y[rows], 100), tx[here])
    test["momentum_only"] = test["mom_126"] + test["mom_252"]
    return test


MODELS = ["momentum_only", "shared_linear", "shared_trees", "sector_model", "own_model", "shared_plus_own"]


def monthly_ic(preds: pd.DataFrame) -> pd.DataFrame:
    """Rank correlation between forecast and outcome each month, on stocks every model could score."""
    both = preds.dropna(subset=MODELS + ["y"])
    return both.groupby(level="date").apply(lambda g: g[MODELS].corrwith(g["y"], method="spearman") if len(g) >= 40 else pd.Series(np.nan, MODELS)).dropna()


if __name__ == "__main__":
    path = ROOT / "data/research/model_scope.pkl"
    pd.to_pickle(dataset(pd.read_pickle(PANEL)), path)
    years = range(2016, 2027 if "--final" in sys.argv else 2020)
    with ProcessPoolExecutor(3) as pool:
        preds = pd.concat(pool.map(one_year, [(path, y) for y in years]))
    ic = monthly_ic(preds)
    for label, part in (("development 2016-2019", ic.loc[:"2019-12-31"]), ("final 2020-2026", ic.loc["2020-01-01":])):
        if part.empty:
            continue
        rows = {m: {"mean_ic": part[m].mean(), "t": newey_west_t(part[m], 2), "share_positive": (part[m] > 0).mean(),
                    "minus_shared": (part[m] - part["shared_linear"]).mean(),
                    "t_minus_shared": newey_west_t(part[m] - part["shared_linear"], 2)} for m in MODELS}
        print(f"\n== {label}: {len(part)} months")
        print(pd.DataFrame(rows).T.round(4).to_string())
        for model, metrics in rows.items():
            experiment_log.record("model_scope", {"model": model, "horizon": HORIZON}, metrics, note=label)

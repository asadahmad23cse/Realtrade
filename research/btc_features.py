"""
Do funding, open interest, sentiment and ETF flows improve Bitcoin forecasts over price alone?

Two checks, both strictly point-in-time and on non-overlapping periods:
1. each input on its own: rank correlation with the next 4h / 24h return;
2. walk-forward models refitted every quarter, with and without the extra inputs.

    python research/btc_features.py        (or give one horizon: 4 or 24)
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
from scipy.stats import norm

from src.data.crypto_history import as_of, cached
from src.research import experiment_log
from src.research.portfolio_backtest import newey_west_t

COST = 0.0006  # per side: 0.05% taker fee plus slippage
PRICE = ["ret_4h", "ret_24h", "ret_7d", "trend", "vol_24h", "volume_z"]
EXTRA = ["funding", "funding_z", "oi_4h", "oi_24h", "fear_greed", "fear_greed_z", "etf_5d_z"]


def z(series: pd.Series, window: int) -> pd.Series:
    return (series - series.rolling(window).mean()) / series.rolling(window).std()


def dataset(step_hours: int) -> pd.DataFrame:
    """One row per decision time. Entry is the next hourly open, exit `step_hours` later."""
    bars = cached("btc_1h", None)
    close, logs = bars["Close"], np.log(bars["Close"]).diff()
    frame = pd.DataFrame({
        "ret_4h": np.log(close).diff(4), "ret_24h": np.log(close).diff(24), "ret_7d": np.log(close).diff(168),
        "trend": np.log(close.ewm(span=21).mean() / close.ewm(span=55).mean()),
        "vol_24h": logs.rolling(24).std(), "volume_z": z(np.log(bars["Volume"].clip(lower=1)), 168),
    })
    funding, flows, mood = cached("funding", None), cached("etf_flows", None), cached("fear_greed", None)
    funding = pd.DataFrame({"funding": funding["funding_rate"], "funding_z": z(funding["funding_rate"], 90)})
    mood = pd.DataFrame({"fear_greed": mood["fear_greed"], "fear_greed_z": z(mood["fear_greed"], 30)})
    flows = pd.DataFrame({"etf_5d_z": z(flows["etf_flow_usd"].rolling(5).sum(), 30)})
    interest = np.log(as_of(frame.index, cached("open_interest", None), "1h")["open_interest"])
    frame["oi_4h"], frame["oi_24h"] = interest.diff(4), interest.diff(24)
    for source, age in ((funding, "9h"), (mood, "3D"), (flows, "5D")):
        frame = frame.join(as_of(frame.index, source, age))
    opens = bars["Open"].shift(-1)
    regular = bars.index.to_series().shift(-step_hours - 1) - bars.index.to_series() == pd.Timedelta(hours=step_hours + 1)
    frame["y"] = (opens.shift(-step_hours) / opens - 1).where(regular)
    hours = frame.index.hour
    return frame[hours % step_hours == 0]


def single_inputs(data: pd.DataFrame, label: str) -> pd.DataFrame:
    rows = {}
    for name in PRICE + EXTRA:
        part = data[[name, "y"]].dropna().rank()
        part = (part - part.mean()) / part.std()
        rows[name] = {"n": len(part), "ic": (part[name] * part["y"]).mean(), "t": newey_west_t(part[name] * part["y"])}
    out = pd.DataFrame(rows).T
    out["p_adjusted"] = np.minimum(2 * (1 - norm.cdf(out["t"].abs())) * len(out), 1.0)  # corrected for testing them all
    for name, row in out.iterrows():
        experiment_log.record("btc_single_input", {"input": name, "horizon": label}, row.to_dict())
    return out


def walk_forward(data: pd.DataFrame, names: list[str], kind: str) -> pd.Series:
    import lightgbm as lgb
    from sklearn.linear_model import Ridge
    out = []
    for quarter in pd.period_range(data.index[0].tz_localize(None) + pd.Timedelta(days=540), data.index[-1].tz_localize(None), freq="Q"):
        start, end = quarter.start_time.tz_localize("UTC"), quarter.end_time.tz_localize("UTC")
        train, test = data[data.index < start - pd.Timedelta(hours=26)], data[(data.index >= start) & (data.index <= end)]
        if test.empty:
            continue
        mean, std = train[names].mean(), train[names].std()
        x, tx = ((d[names] - mean).div(std).clip(-4, 4).fillna(0.0) for d in (train, test))
        y = train["y"].clip(train["y"].quantile(0.01), train["y"].quantile(0.99))
        model = Ridge(alpha=len(x) * 0.1) if kind == "linear" else lgb.LGBMRegressor(
            n_estimators=150, learning_rate=0.02, num_leaves=7, min_child_samples=200, subsample=0.7, subsample_freq=1, n_jobs=1, verbose=-1, random_state=0)
        out.append(pd.Series(model.fit(x, y).predict(tx), test.index))
    return pd.concat(out)


def judge(pred: pd.Series, y: pd.Series, per_year: float) -> tuple[dict, pd.Series]:
    both = pd.concat([pred.rename("p"), y.rename("y")], axis=1).dropna()
    side = np.sign(both["p"])
    gross = side * both["y"]
    net = gross - side.diff().abs().fillna(1.0) * COST
    return {"n": len(both), "ic": both["p"].corr(both["y"], method="spearman"), "hit": (np.sign(both["y"]) == side).mean(),
            "gross_sharpe": gross.mean() / gross.std() * np.sqrt(per_year), "net_sharpe": net.mean() / net.std() * np.sqrt(per_year),
            "net_t": newey_west_t(net)}, net


if __name__ == "__main__":
    for step in [int(a) for a in sys.argv[1:]] or [4, 24]:
        full = dataset(step).dropna(subset=["y", "ret_7d"])
        print(f"\n== next {step}h, each input alone ({full.index[0].date()} to {full.index[-1].date()})")
        print(single_inputs(full, f"{step}h").round(4).to_string())
        for start, extra, tag in (("2020-09-02", EXTRA[:-1], "since 2020, no ETF data"), ("2024-02-15", EXTRA, "since ETFs began")):
            data, rows, nets = full[full.index >= start], {}, {}
            for kind in ("linear", "trees"):
                for label, names in (("price only", PRICE), ("price + extras", PRICE + extra), ("extras only", extra)):
                    key = f"{kind}: {label}"
                    rows[key], nets[key] = judge(walk_forward(data, names, kind), data["y"], 365 * 24 / step)
                rows[f"{kind}: price + extras"]["gain_t"] = newey_west_t(nets[f"{kind}: price + extras"] - nets[f"{kind}: price only"])
            table = pd.DataFrame(rows).T
            print(f"\n-- walk-forward, {tag}")
            print(table.round(4).to_string())
            for key, row in rows.items():
                experiment_log.record("btc_walk_forward", {"model": key, "horizon": step, "sample": tag}, row)

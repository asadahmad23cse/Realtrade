"""
The calculations behind the quant terminal: signal, factors, indicators, statistics, levels and backtests for one share.

Everything up to a day uses only prices up to that day's close, and every imagined trade starts at the next
open. The signal is the project's own factor model. It hasn't passed testing, so each answer carries what
happened after the same signal in the past instead of a made-up confidence.
"""

from __future__ import annotations

import math
import warnings
from datetime import date

import numpy as np
import pandas as pd

from src.alpha.factor_model import ALPHA_THRESHOLD, IC_WINDOW, TURNOVER_AUTOCORR_THRESHOLD, AlphaFactorModel
from src.dashboard.terminal.nse import clean
from src.experiment.results_drift import DESIGN
from src.features.engineer import FeatureEngineer
from src.features.hurst import compute_hurst, hurst_label
from src.risk.india_charges import average_side_fraction

YEAR = 252
LONGER_IC = 126
HOLD = 5            # sessions after a signal, the horizon of its track record
MIN_INDICATORS, MIN_SIGNAL = 120, 300
FACTORS = {"F1": ("Momentum", "Rise over 1 to 60 days, against its own recent past"), "F2": ("Mean reversion", "How far below its 20-day average"),
           "F3": ("Volume", "On-balance volume, money flow and volume trend"), "F5": ("Volatility squeeze", "Calm ranges, and breakouts from them"),
           "F8": ("Price pressure", "Buying or selling pressure, estimated from daily bars")}
STRATEGIES = {"quant": "Quant signal", "momentum": "Momentum", "reversion": "Mean reversion", "trend": "20/50-day trend"}


def ready() -> None:
    """Load the slow statistics library early, so the first share doesn't wait for it."""
    import hmmlearn.hmm  # type: ignore[import]  # noqa: F401


def bars_from(candles: list[list]) -> pd.DataFrame:
    """Candles as the chart gets them: [time, open, high, low, close, volume]."""
    frame = pd.DataFrame(candles, columns=["time", "Open", "High", "Low", "Close", "Volume"]).astype(float)
    frame.index = pd.to_datetime(frame.pop("time"), unit="s")
    return frame


def features(bars: pd.DataFrame, need: int) -> pd.DataFrame:
    if len(bars) < need:
        raise ValueError(f"Needs at least {need} bars. This share has {len(bars)}.")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        out = FeatureEngineer().compute_all_features(bars, timeframe="daily")
    if out.empty:
        raise ValueError("This share's price or volume moved too little to calculate anything")
    return out


# ---- signal ---------------------------------------------------------------------------------------------------

def signal_history(feats: pd.DataFrame) -> pd.DataFrame:
    """
    The factor model's score for every day, as it could have been known at that close.

    Each factor is weighted by its recent link (correlation) with the next day's return. A factor counts for
    less when it flips daily, and for nothing unless its link over six months is clearly not negative.
    """
    model = AlphaFactorModel()
    momentum = model._factor1_momentum(feats)
    values = pd.DataFrame({"F1": momentum, "F2": model._factor2_mean_reversion(feats), "F3": model._factor3_volume(feats),
                           "F5": model._factor5_volatility_squeeze(feats, momentum), "F8": model._factor8_microstructure(feats)})
    returns, out = feats["Returns"], values.copy()
    for name, factor in values.items():
        before = factor.shift(1)  # yesterday's factor against today's return: both known at today's close
        link = before.rolling(IC_WINDOW).corr(returns)
        longer = before.rolling(LONGER_IC).corr(returns).clip(-0.999, 0.999)
        lowest = np.tanh(np.arctanh(longer) - 1.96 / math.sqrt(LONGER_IC - 3))
        steady = factor.rolling(IC_WINDOW).corr(before).clip(lower=0) / TURNOVER_AUTOCORR_THRESHOLD
        out[f"{name}_weight"] = (link * steady.clip(0.25, 1.0)).where(lowest >= -0.03, 0.0)
    weights = out[[f"{n}_weight" for n in values]].to_numpy()
    total = np.maximum(np.abs(weights).sum(axis=1), 0.1)
    out["score"] = (weights * values.to_numpy()).sum(axis=1) / total
    ready = np.arange(len(out)) >= IC_WINDOW + LONGER_IC
    out["score"] = out["score"].where(ready & np.isfinite(out["score"]))
    out["side"] = np.select([out["score"] > ALPHA_THRESHOLD, out["score"] < -ALPHA_THRESHOLD], [1, -1], 0)
    return out


def after(bars: pd.DataFrame, sessions: int) -> pd.Series:
    """Return from the next open to the open `sessions` later."""
    return bars["Open"].shift(-1 - sessions) / bars["Open"].shift(-1) - 1


def wilson(wins: int, n: int) -> tuple[float, float] | tuple[None, None]:
    """95% range of a true rate, given wins out of n."""
    if not n:
        return None, None
    z, p = 1.96, wins / n
    middle, half = (p + z * z / (2 * n)) / (1 + z * z / n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return middle - half, middle + half


def round_trip(day: date) -> float:
    return 2 * (average_side_fraction(max(day, date(2027, 1, 1))) + DESIGN["slippage"])  # today's rates, also for older days


def track_record(bars: pd.DataFrame, history: pd.DataFrame, side: int) -> dict:
    """What followed this share's earlier signals of the same kind. Overlapping ones are counted once."""
    later = after(bars, HOLD).reindex(history.index)
    usual = later[history["score"].notna()].dropna()
    picked, free = [], -1
    for i, (now, value) in enumerate(zip(history["side"].to_numpy(), later.to_numpy())):
        if now == side and i >= free and math.isfinite(value):
            picked.append(value)
            free = i + HOLD
    n = len(picked)
    right = sum(bool(v * (side or 1) > 0) for v in picked)
    low, high = wilson(right, n)
    average = float(np.mean(picked)) if n else None
    edge = None if average is None else (average - float(usual.mean())) * (side or 1)
    return {"sessions": HOLD, "count": n, "right": right, "rate": right / n if n else None, "low": low, "high": high, "average": average,
            "usual": float(usual.mean()) if len(usual) else None, "usual_rate": float((usual > 0).mean()) if len(usual) else None,
            "edge_after_costs": None if edge is None else edge - round_trip(bars.index[-1].date())}


def console(bars: pd.DataFrame, feats: pd.DataFrame, history: pd.DataFrame) -> dict:
    last, now = feats.iloc[-1], history.iloc[-1]
    score, side = clean(now["score"]), int(now["side"])
    close, atr = float(last["Close"]), float(last["ATR_14"])
    runs = history["side"].ne(history["side"].shift()).cumsum()
    begins = history[history["side"].ne(history["side"].shift()) & history["side"].ne(0)]
    return {
        "side": {1: "BUY", -1: "SELL", 0: "HOLD"}[side], "score": score, "strength": None if score is None else round(100 * abs(math.tanh(score))),
        "days_in_state": int((runs == runs.iloc[-1]).sum()), "threshold": ALPHA_THRESHOLD,
        "record": {name: track_record(bars, history, code) for name, code in (("BUY", 1), ("SELL", -1))},
        "levels": {"entry": close, "stop": close - 2 * atr, "target": close + 3 * atr, "atr": atr, "atr_pct": atr / close, "reward_risk": 1.5},
        "factors": [{"id": k, "name": name, "meaning": text, "value": clean(now[k]), "weight": clean(now[f"{k}_weight"]),
                     "push": clean(now[k] * now[f"{k}_weight"])} for k, (name, text) in FACTORS.items()],
        "score_line": [[int(t.timestamp()), round(float(v), 3)] for t, v in history["score"].dropna().tail(YEAR).items()],
        "marks": [{"time": int(t.timestamp()), "side": int(s)} for t, s in begins["side"].items()],
    }


# ---- indicators -----------------------------------------------------------------------------------------------

def wilder(series: pd.Series, n: int = 14) -> pd.Series:
    return series.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def directional(bars: pd.DataFrame, n: int = 14) -> tuple[pd.Series, pd.Series, pd.Series]:
    """ADX with its rising and falling lines."""
    up, down = bars["High"].diff(), -bars["Low"].diff()
    before = bars["Close"].shift(1)
    reach = wilder(pd.concat([bars["High"] - bars["Low"], (bars["High"] - before).abs(), (bars["Low"] - before).abs()], axis=1).max(axis=1), n).replace(0, np.nan)
    plus = 100 * wilder(up.where((up > down) & (up > 0), 0.0), n) / reach
    minus = 100 * wilder(down.where((down > up) & (down > 0), 0.0), n) / reach
    return wilder(100 * (plus - minus).abs() / (plus + minus).replace(0, np.nan), n), plus, minus


def supertrend(bars: pd.DataFrame, n: int = 10, by: float = 3.0) -> tuple[float, int]:
    """Latest line and direction (1 rising, -1 falling)."""
    high, low, close = (bars[c].to_numpy() for c in ("High", "Low", "Close"))
    before = np.roll(close, 1)
    before[0] = close[0]
    reach = wilder(pd.Series(np.maximum.reduce([high - low, np.abs(high - before), np.abs(low - before)])), n).to_numpy()
    upper, lower, way = (high + low) / 2 + by * reach, (high + low) / 2 - by * reach, 1
    for i in range(n, len(close)):
        if math.isfinite(upper[i - 1]):
            upper[i] = upper[i] if upper[i] < upper[i - 1] or close[i - 1] > upper[i - 1] else upper[i - 1]
            lower[i] = lower[i] if lower[i] > lower[i - 1] or close[i - 1] < lower[i - 1] else lower[i - 1]
            way = 1 if close[i] > upper[i - 1] else -1 if close[i] < lower[i - 1] else way
    return float(lower[-1] if way > 0 else upper[-1]), way


def indicators(bars: pd.DataFrame) -> dict:
    """Common indicators with their textbook reading: 1 bullish, -1 bearish, 0 neutral."""
    feats = features(bars, MIN_INDICATORS)
    f, close = feats.iloc[-1], float(bars["Close"].iloc[-1])
    adx, plus, minus = (float(x.iloc[-1]) for x in directional(bars))
    typical = bars[["High", "Low", "Close"]].mean(axis=1)
    flow = typical * bars["Volume"]
    gained, lost = (flow.where(typical.diff() * s > 0, 0.0).rolling(14).sum().iloc[-1] for s in (1, -1))
    mfi = 100 * gained / (gained + lost) if gained + lost else None
    line, way = supertrend(bars)

    def edges(value, low, high):  # low is cheap, high is stretched
        return 0 if value is None or not math.isfinite(value) else 1 if value < low else -1 if value > high else 0

    def sign(value):
        return 0 if value is None or not math.isfinite(value) else int(np.sign(value))
    averages = [{"name": f"{n}-bar average", "value": (v := float(bars["Close"].tail(n).mean())), "reading": sign(close - v)} for n in (10, 20, 50, 100, 200) if len(bars) >= n]
    averages += [{"name": f"{n}-bar exponential", "value": (v := float(bars["Close"].ewm(span=n, adjust=False).mean().iloc[-1])), "reading": sign(close - v)} for n in (12, 26)]
    averages += [{"name": "Ichimoku cloud top", "value": (v := float(max(f["Ichimoku_SpanA"], f["Ichimoku_SpanB"]))), "reading": sign(close - v)},
                 {"name": "Supertrend (10, 3)", "value": line, "reading": way}]
    band = (close - f["BB_Lower"]) / (f["BB_Upper"] - f["BB_Lower"]) if f["BB_Std"] else None
    momentum = [
        {"name": "RSI (14)", "value": f["RSI"], "reading": edges(f["RSI"], 30, 70), "low": 30, "high": 70, "range": [0, 100]},
        {"name": "Stochastic %K (14)", "value": f["Stoch_K"], "reading": edges(f["Stoch_K"], 20, 80), "low": 20, "high": 80, "range": [0, 100]},
        {"name": "Money flow index (14)", "value": mfi, "reading": edges(mfi, 20, 80), "low": 20, "high": 80, "range": [0, 100]},
        {"name": "Williams %R (14)", "value": f["Williams_R"], "reading": edges(f["Williams_R"], -80, -20), "low": -80, "high": -20, "range": [-100, 0]},
        {"name": "CCI (20)", "value": f["CCI"], "reading": edges(f["CCI"], -100, 100), "low": -100, "high": 100, "range": [-250, 250]},
        {"name": "Bollinger %B (20, 2)", "value": None if band is None else 100 * band, "reading": edges(band, 0, 1), "low": 0, "high": 100, "range": [-25, 125]},
        {"name": "MACD above its signal", "value": f["MACD_Hist"], "reading": sign(f["MACD_Hist"])},
        {"name": "Rate of change (10)", "value": f["ROC_10d"], "reading": sign(f["ROC_10d"])},
        {"name": "ADX (14), direction", "value": adx, "reading": sign(plus - minus) if adx > 20 else 0, "extra": f"+DI {plus:.0f}, −DI {minus:.0f}"},
    ]
    volume = [
        {"name": "Volume against 20 bars", "value": f["Volume_Ratio"], "text": "High" if f["Volume_Ratio"] > 1.5 else "Low" if f["Volume_Ratio"] < 0.7 else "Normal", "reading": 0},
        {"name": "Chaikin money flow (20)", "value": f["CMF"], "text": "Accumulation" if f["CMF"] > 0.05 else "Distribution" if f["CMF"] < -0.05 else "Neutral", "reading": 1 if f["CMF"] > 0.05 else -1 if f["CMF"] < -0.05 else 0},
        {"name": "On-balance volume, 5 bars", "value": None, "text": "Rising" if f["OBV_Slope"] > 0 else "Falling", "reading": sign(f["OBV_Slope"])},
        {"name": "Up-day less down-day volume", "value": f["Order_Imbalance"], "text": "Buying" if f["Order_Imbalance"] > 0.1 else "Selling" if f["Order_Imbalance"] < -0.1 else "Even", "reading": 1 if f["Order_Imbalance"] > 0.1 else -1 if f["Order_Imbalance"] < -0.1 else 0},
    ]
    volatility = [{"name": "Average true range (14)", "value": f["ATR_14"], "text": f"{100 * f['ATR_14'] / close:.1f}% of price"},
                  {"name": "Range, against 90 bars", "value": f["ATR_Percentile"], "text": "percentile"},
                  {"name": "Bollinger width", "value": 100 * f["BB_Width"], "text": "% of price"},
                  {"name": "Squeeze", "value": None, "text": "On: unusually calm" if f["Keltner_Squeeze"] else "Off"},
                  {"name": "Ulcer index (14)", "value": f["Ulcer_Index"], "text": "depth of falls"}]
    groups = {"averages": averages, "momentum": momentum, "volume": volume, "volatility": volatility}
    for rows in groups.values():
        for row in rows:
            row["value"] = clean(row["value"])
    counted = [r["reading"] for name in ("averages", "momentum", "volume") for r in groups[name]]
    return {**groups, "bars": len(bars), "bullish": counted.count(1), "bearish": counted.count(-1), "neutral": counted.count(0)}


# ---- statistics -----------------------------------------------------------------------------------------------

def half_life(close: pd.Series) -> float | None:
    """Sessions for half of a gap from the average to close, from a fitted AR(1). None when prices don't return."""
    logs = np.log(close.tail(YEAR).to_numpy())
    slope = np.polyfit(logs[:-1] - logs[:-1].mean(), np.diff(logs), 1)[0]
    return float(-math.log(2) / math.log1p(slope)) if -1 < slope < 0 else None


def variance_ratio(returns: np.ndarray, q: int = 5) -> tuple[float, float]:
    """Lo and MacKinlay: above 1 trends, below 1 reverses. The z value allows for changing volatility."""
    r = returns - returns.mean()
    total = float((r ** 2).sum())
    links = [float((r[k:] * r[:-k]).sum()) / total for k in range(1, q)]
    noise = [float((r[k:] ** 2 * r[:-k] ** 2).sum()) / total ** 2 for k in range(1, q)]
    ratio = 1 + 2 * sum((1 - k / q) * link for k, link in enumerate(links, 1))
    spread = math.sqrt(sum((2 * (1 - k / q)) ** 2 * v for k, v in enumerate(noise, 1)))
    return ratio, (ratio - 1) / spread if spread else 0.0


def regime(returns: pd.Series) -> dict | None:
    """Hidden Markov model with three states, named by their average return. Fitted on the same history it describes."""
    from hmmlearn.hmm import GaussianHMM  # type: ignore[import]

    data = pd.DataFrame({"r": returns, "v": returns.rolling(20).std()}).dropna()
    if len(data) < 250:
        return None
    scaled = ((data - data.mean()) / data.std()).to_numpy()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model = GaussianHMM(n_components=3, covariance_type="diag", n_iter=60, random_state=7).fit(scaled)
            chance = model.predict_proba(scaled)
    except ValueError:
        return None
    share, mean = chance.sum(axis=0), (chance * data[["r"]].to_numpy()).sum(axis=0)
    if (share < 5).any() or not np.isfinite(chance).all():
        return None
    mean = mean / share
    spread = np.sqrt((chance * (data[["r"]].to_numpy() - mean) ** 2).sum(axis=0) / share)
    order = np.argsort(mean)
    return {"states": [{"name": name, "chance": float(chance[-1, k]), "yearly_return": float(mean[k] * YEAR), "volatility": float(spread[k] * math.sqrt(YEAR)),
                        "share_of_time": float(share[k] / len(data)), "stay": float(model.transmat_[k, k])} for name, k in zip(("Weak", "Middle", "Strong"), order)]}


def outlook(returns: np.ndarray, close: float, sessions: int = 20, paths: int = 4000) -> list[dict]:
    """Range of prices if the next month behaves like random weeks of the past year, without a trend."""
    past = returns[-YEAR:] - returns[-YEAR:].mean()
    rng = np.random.default_rng(7)
    starts = rng.integers(0, len(past) - 5, size=(paths, math.ceil(sessions / 5)))
    steps = past[(starts[..., None] + np.arange(5)).reshape(paths, -1)[:, :sessions]]
    ends = close * np.exp(np.cumsum(np.log1p(steps), axis=1))
    return [{"sessions": n, **{f"p{q}": float(np.percentile(ends[:, n - 1], q)) for q in (5, 25, 50, 75, 95)}} for n in (1, 5, 10, 20)]


def statistics(bars: pd.DataFrame, benchmark: list[list] | None) -> dict:
    returns = bars["Close"].pct_change().dropna()
    r, recent = returns.to_numpy(), returns.tail(YEAR).to_numpy()
    close = bars["Close"]
    mean, sd = recent.mean(), recent.std(ddof=1)
    below = math.sqrt(float((np.minimum(recent, 0) ** 2).mean()))
    skew, tails = float(pd.Series(recent).skew()), float(pd.Series(recent).kurt())
    cut95, cut99 = np.percentile(recent, [5, 1])
    drop = close / close.cummax() - 1
    weights = 0.94 ** np.arange(len(recent))[::-1]
    link = float(pd.Series(recent).autocorr(1))
    ratio, ratio_z = variance_ratio(r)
    hurst = compute_hurst(close)
    half = half_life(close)
    out = {"yearly_return": mean * YEAR, "volatility": sd * math.sqrt(YEAR), "volatility_now": math.sqrt(float((weights * recent ** 2).sum() / weights.sum()) * YEAR),
           "sharpe": mean / sd * math.sqrt(YEAR) if sd else None, "sharpe_error": math.sqrt((1 + 0.5 * (mean / sd) ** 2) / len(recent)) * math.sqrt(YEAR) if sd else None,
           "sortino": mean / below * math.sqrt(YEAR) if below else None, "skew": skew, "tails": tails, "var95": -cut95, "var99": -cut99,
           "shortfall95": -float(recent[recent <= cut95].mean()), "worst_day": float(recent.min()), "best_day": float(recent.max()),
           "drawdown": float(drop.iloc[-1]), "max_drawdown": float(drop.min()), "link": link, "link_noise": 1.96 / math.sqrt(len(recent)),
           "variance_ratio": ratio, "variance_ratio_z": ratio_z, "hurst": hurst, "hurst_label": hurst_label(hurst), "half_life": half,
           "gap_from_average": float((close.iloc[-1] - close.tail(20).mean()) / close.tail(20).std()) if close.tail(20).std() else None,
           "beta": None, "alpha": None, "correlation": None}
    if benchmark:
        line = pd.Series({pd.Timestamp(t, unit="s").normalize(): v for t, v in benchmark})
        both = pd.concat([close.rename("a").set_axis(close.index.normalize()), line.rename("b")], axis=1, join="inner").pct_change().dropna().tail(YEAR)
        if len(both) > 100 and both["b"].var() > 0:
            beta = both["a"].cov(both["b"]) / both["b"].var()
            out |= {"beta": beta, "alpha": (both["a"].mean() - beta * both["b"].mean()) * YEAR, "correlation": both["a"].corr(both["b"])}
    edges = np.linspace(-0.06, 0.06, 25)
    counts, _ = np.histogram(np.clip(recent, -0.0599, 0.0599), edges)
    return {"figures": {k: clean(v) if not isinstance(v, str) else v for k, v in out.items()}, "regime": regime(returns), "outlook": outlook(r, float(close.iloc[-1])),
            "histogram": [{"from": float(a), "to": float(b), "count": int(n)} for a, b, n in zip(edges[:-1], edges[1:], counts)]}


# ---- levels ---------------------------------------------------------------------------------------------------

def levels(bars: pd.DataFrame, sessions: int = 120) -> dict:
    last, recent = bars.iloc[-1], bars.tail(sessions)
    close, pivot, width = float(last["Close"]), float(last[["High", "Low", "Close"]].mean()), float(last["High"] - last["Low"])
    pivots = [("R2", pivot + width), ("R1", 2 * pivot - last["Low"]), ("Pivot", pivot), ("S1", 2 * pivot - last["High"]), ("S2", pivot - width)]
    high, low, n = recent["High"], recent["Low"], 11  # a turn needs five quieter bars on both sides, so the newest five can't be one
    tops = high[high == high.rolling(n, center=True).max()]
    dips = low[low == low.rolling(n, center=True).min()]
    turns = [(float(v), t, "top") for t, v in tops.items()] + [(float(v), t, "dip") for t, v in dips.items()]
    near = lambda rows: [{"price": v, "date": t.date().isoformat(), "kind": k, "distance": v / close - 1} for v, t, k in rows[:4]]  # noqa: E731
    edges = np.linspace(float(low.min()), float(high.max()), 25)
    typical = recent[["High", "Low", "Close"]].mean(axis=1)
    traded, _ = np.histogram(typical, edges, weights=recent["Volume"])
    most = int(traded.argmax())
    return {"pivots": [{"name": k, "price": float(v), "distance": float(v) / close - 1} for k, v in pivots],
            "above": near(sorted(t for t in turns if t[0] > close)), "below": near(sorted((t for t in turns if t[0] <= close), reverse=True)),
            "profile": [{"from": float(a), "to": float(b), "share": float(v / traded.sum()) if traded.sum() else 0.0} for a, b, v in zip(edges[:-1], edges[1:], traded)],
            "busiest": [float(edges[most]), float(edges[most + 1])], "sessions": len(recent), "close": close}


# ---- backtests ------------------------------------------------------------------------------------------------

def held(feats: pd.DataFrame, history: pd.DataFrame, name: str) -> pd.Series:
    """1 when the rule wants to own the share, decided at each close. Rules that buy and sell keep the share in between."""
    if name == "trend":
        return (feats["SMA_20"] > feats["SMA_50"]).astype(float)
    value, buy, sell = {"quant": (history["score"], ALPHA_THRESHOLD, -ALPHA_THRESHOLD), "momentum": (history["F1"], 0.5, -0.5), "reversion": (history["F2"], 1.0, 0.0)}[name]
    state = pd.Series(np.nan, index=history.index)
    state[value > buy] = 1.0
    state[value < sell] = 0.0
    return state.ffill().fillna(0.0)


def measure(line: np.ndarray) -> dict:
    """Figures of a line that began at 1 just before its first value."""
    daily = line[1:] / np.concatenate([[1.0], line[1:-1]]) - 1  # the first step includes the cost of a purchase on day one
    sd = daily.std(ddof=1)
    return {"total": float(line[-1] - 1), "sharpe": float(daily.mean() / sd * math.sqrt(YEAR)) if sd else None,
            "max_drawdown": float((line / np.maximum.accumulate(np.maximum(line, 1.0)) - 1).min())}


def account(opens: pd.Series, own: pd.Series, cost: float) -> dict:
    """
    One rupee that owns the share (1) or cash (0), valued at each open just after that open's trade.

    A purchase or sale costs `cost` of the value when it happens, never before. So a position still held at the end
    has paid to buy but not to sell: its gain is unrealised, and `if_sold` says what selling at the last open would leave.
    Exactly: 1 + total = product of (1 + result) over finished trades x (1 + result) of the one still held.
    """
    price, holding = opens.to_numpy(), own.to_numpy()
    swap = np.abs(np.diff(holding, prepend=0.0))
    grown = np.concatenate([[1.0], 1 + holding[:-1] * (price[1:] / price[:-1] - 1)])
    line = np.cumprod(grown * (1 - swap * cost))
    trades, start = [], None
    for i, now in enumerate(holding):
        if now and start is None:
            start = i
        elif not now and start is not None:
            trades.append((start, i, False))
            start = None
    if start is not None:
        trades.append((start, len(price) - 1, True))
    log = [{"from": opens.index[i].date().isoformat(), "to": opens.index[j].date().isoformat(), "entry": float(price[i]), "exit": float(price[j]), "open": still,
            "result": float((1 - cost) ** (1 if still else 2) * price[j] / price[i] - 1), "if_sold": float((1 - cost) ** 2 * price[j] / price[i] - 1)}
           for i, j, still in trades]
    closed, held_now = [t for t in log if not t["open"]], log[-1] if log and log[-1]["open"] else None
    return {**measure(line), "if_sold": float(line[-1] * (1 - cost if held_now else 1) - 1), "realised": float(np.prod([1 + t["result"] for t in closed]) - 1),
            "unrealised": held_now["result"] if held_now else None, "closed": len(closed), "won": sum(t["result"] > 0 for t in closed),
            "time_held": float(holding[:-1].mean()), "log": log, "line": line}


def backtest(bars: pd.DataFrame, feats: pd.DataFrame, history: pd.DataFrame) -> dict:
    """Own the share or hold cash. Trades at the next open, with charges and slippage when they happen."""
    first = history["score"].first_valid_index()
    if first is None:
        raise ValueError("Too little history for a backtest")
    opens = bars["Open"].loc[first:].iloc[1:]  # decided at one close, done at the next open
    if len(opens) < 3:
        raise ValueError("Too little history for a backtest")
    cost = round_trip(bars.index[-1].date()) / 2
    show = lambda out: {**out, "log": out["log"][::-1][:40], "line": [round(float(v), 4) for v in out["line"]]}  # noqa: E731
    holding = account(opens, pd.Series(1.0, index=opens.index), cost)
    steps = lambda out: np.diff(out["line"]) / out["line"][:-1]  # noqa: E731
    rules = []
    for name, title in STRATEGIES.items():
        out = account(opens, held(feats, history, name).shift(1).reindex(opens.index).fillna(0.0), cost)
        gap = steps(out) - steps(holding)
        noise = gap.std(ddof=1) / math.sqrt(len(gap))
        rules.append({"id": name, "name": title, **show(out), "t_against_holding": float(gap.mean() / noise) if noise > 1e-12 else None})
    return {"from": opens.index[0].date().isoformat(), "to": opens.index[-1].date().isoformat(), "sessions": len(opens) - 1, "cost_each_side": cost,
            "rules": rules, "holding": show(holding), "times": [int(t.timestamp()) for t in opens.index]}


def study(bars: pd.DataFrame, benchmark: list[list] | None) -> dict:
    """Everything the quant terminal shows for one share."""
    feats = features(bars, MIN_SIGNAL)
    history = signal_history(feats)
    return {"console": console(bars, feats, history), "statistics": statistics(bars, benchmark), "levels": levels(bars), "backtest": backtest(bars, feats, history)}

"""
Build every research dataset into data/research.

NSE files are downloaded only with permission (see src/data/nse_history.py); otherwise
the years already on disk are used.
"""

import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.data import crypto_history as crypto, nse_actions, nse_history
from src.research.india_panel import build

ALL_YEARS = range(2012, date.today().year + 1)


def available_years() -> list[int]:
    if nse_history.has_permission():
        for year in ALL_YEARS:
            nse_history.download_year(year)
            nse_actions.download_year(year)
            print("NSE", year, "ready", flush=True)
    years = [
        year for year in ALL_YEARS
        if (nse_history.CACHE / f"{year}.csv.gz").exists() and (nse_actions.CACHE / f"{year}.csv.gz").exists()
    ]
    if not years:
        nse_history.require_permission()
    return years


if __name__ == "__main__":
    years = available_years()
    print(f"NSE years used: {years[0]} to {years[-1]}", flush=True)
    panel = build(nse_history.load(years), nse_actions.load(years), keep_top=300)
    import pandas as pd
    pd.to_pickle(panel, ROOT / "data/research/india_panel.pkl")
    for interval, start in (("5m", "2020-12-01"), ("15m", "2020-06-01"), ("1h", "2019-06-01"), ("4h", "2019-06-01"), ("1d", "2018-06-01")):
        crypto.cached(f"btc_{interval}", lambda: crypto.klines(interval, start))
    crypto.cached("funding", lambda: crypto.funding("2019-09-01"))
    crypto.cached("fear_greed", crypto.fear_greed)
    crypto.cached("etf_flows", crypto.etf_flows)
    crypto.cached("open_interest", lambda: crypto.open_interest(date(2020, 9, 1), date.today() - timedelta(days=2)))
    print("done")

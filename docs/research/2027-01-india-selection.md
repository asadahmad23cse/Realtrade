# Broad market, watchlist or hybrid? (Indian equities)

**Short answer:** concentrating on a few stocks did not reliably beat owning the broad liquid market in 2020-2026, and giving each stock its own model forecast worse than one shared model. Nothing here is approved for trading.

## Data

- NSE daily files, 2012-01-02 to 2026-12-31, including 81 companies in the universe that have since stopped trading.
- Splits, bonuses and dividends come from NSE's daily bulletin. For 55 randomly checked stocks, the median stock matched Yahoo's return within 0.5% on 99.5% of days. Of 33 splits compared, 31 agreed; the other two looked like errors in Yahoo's data.
- Universe: the 200 most traded stocks over the previous 126 days, re-evaluated daily. This approximates the Nifty 200; it is not the official membership list.
- Trades happen at the next day's open and cost 0.25% per side. A stock that stops trading for 60 sessions is closed at -30% (a -100% version was also run).

Rules were developed on 2013-2019. The primary rules and the pass mark (beat both benchmarks in 2020-2026 with t above 2 against the broad market) were recorded in `research_log/experiments.jsonl` before 2020-2026 was opened.

**Data permission:** the files were collected with a script, which NSE's [website terms](https://www.nseindia.com/nse-terms-of-use) bar without permission. The raw data was never published. The downloader is now off, and this study should not be extended until NSE gives permission or a licensed source replaces the files.

## Selection rules, annual return after costs

| Rule | 2013-2019 | 2020-2026 | 2020-2026 vs broad | t |
|---|---:|---:|---:|---:|
| Broad: all 200, equal weight | 7.3% | 17.8% | | |
| NIFTY 50 fund | 11.5% | 12.3% | -5.5% | -1.5 |
| **Momentum, top 30** (primary) | 17.4% | 21.5% | +3.7% | 1.0 |
| **Momentum + low volatility, top 30** (primary) | 17.7% | 17.2% | -0.6% | -0.3 |
| **Momentum + low volatility, top 10** (primary) | 24.9% | 16.0% | -1.8% | -0.4 |
| Momentum, top 20 | 20.1% | 19.4% | +1.6% | 0.5 |
| Momentum, top 10 | 20.8% | 23.1% | +5.3% | 1.0 |
| Momentum, top 5 | 16.6% | 24.5% | +6.7% | 1.0 |
| Low volatility, top 30 | 14.6% | 13.1% | -4.7% | -1.2 |
| One-month losers, top 30 | -2.9% | 10.4% | -7.4% | -1.6 |
| Near 52-week high, top 30 | 10.2% | 15.7% | -2.1% | -0.5 |
| Fixed watchlist, 15 stocks | 7.7% | 15.6% | -2.2% | -0.5 |
| Fixed watchlist, best 5 | 9.2% | 11.2% | -6.6% | -1.1 |
| Hybrid 15 core + 10 rotating + 5 emerging | 14.1% | 17.7% | -0.1% | 0.0 |

No rule met the pass mark. The best rule of 2013-2019 (momentum + low volatility, top 10) fell behind the broad market afterwards, a typical result of picking the best of many.

Momentum is the only idea that stayed ahead of the broad market in both periods. It is a candidate for paper trading, not a proven edge. Every stock portfolio here also lost 28-50% at its worst point in 2020-2026.

## One model per stock, or one for all?

Mean monthly rank correlation between forecast and next-month relative return, on identical stock-months:

| Model | 2016-2019 | 2020-2026 | t, 2020-2026 |
|---|---:|---:|---:|
| Momentum only, no fitting | 0.065 | 0.024 | 1.4 |
| Shared linear | 0.066 | 0.025 | 1.1 |
| Shared trees (LightGBM) | 0.071 | 0.017 | 1.3 |
| One model per sector-like group | 0.001 | 0.022 | 1.5 |
| One model per stock | 0.012 | 0.009 | 0.6 |
| Shared plus a stock-specific correction | 0.026 | 0.018 | 1.1 |

Per-stock models were the weakest, though the gap in 2020-2026 is within chance. Four years of one stock is too little data to learn from. Machine learning did not beat simple momentum.

## What this means for the design

- **Scan broadly** and let one shared model rank stocks.
- **Research deeply** for facts the price model cannot see (results, filings, governance, catalysts), stored as dated company profiles. Their value must be proven forward, because Claude already knows how past events ended.
- **Trade selectively**, holding around 20-30 names: a fixed list of 15 added nothing, and holding only five names had the largest drawdown of the momentum rules.
- Treat "how this stock behaves" as a hypothesis with a sample size, not as knowledge.

## Not tested

Earnings surprises, revenue growth, institutional holdings, news and official sector labels: no free point-in-time history was available. Any weights for those factors are unvalidated. Some dividends are announced without an amount, so returns are slightly understated.

Reproduce (needs the NSE files already on disk): `python research/build_data.py`, `python research/india_selection.py --final`, `python research/model_scope.py --final`

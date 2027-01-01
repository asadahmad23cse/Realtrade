# Do funding, open interest, ETF flows and sentiment help predict Bitcoin?

**Short answer:** not detectably. No extra input passed on its own, and adding them to a price-only model did not improve it by more than chance.

Point-in-time data: Binance candles and funding, Binance archive open interest (from September 2020), Fear & Greed index, US spot ETF flows (from January 2024, used 36 hours after each session starts). ETF figures are the source's corrected history, so they may differ slightly from what was visible on the day.

## Each input alone, rank correlation with the next return

p is corrected for testing 13 inputs.

| Input | Next 4h | p | Next 24h | p |
|---|---:|---:|---:|---:|
| Funding rate | -0.003 | 1.0 | -0.012 | 1.0 |
| Funding, relative to its recent average | -0.011 | 1.0 | -0.023 | 1.0 |
| Open interest change, 4h | 0.000 | 1.0 | -0.017 | 1.0 |
| Open interest change, 24h | -0.010 | 1.0 | -0.032 | 1.0 |
| Fear & Greed | 0.013 | 1.0 | 0.029 | 1.0 |
| Fear & Greed, relative to its recent average | 0.002 | 1.0 | 0.021 | 1.0 |
| ETF flow, 5 days | 0.013 | 1.0 | 0.001 | 1.0 |
| Last 4h return (price) | **-0.063** | <0.001 | -0.030 | 1.0 |
| Last 24h return (price) | **-0.048** | <0.001 | -0.050 | 0.16 |

Short-term reversal in price is real but too small to trade: price-only models lose money after 0.06% per side.

## Walk-forward models, net Sharpe after costs

| Sample and horizon | Price only | Price + extras | t of the improvement |
|---|---:|---:|---:|
| Since 2020, 4h, linear | -1.23 | -0.42 | 1.9 |
| Since 2020, 4h, trees | -1.60 | -1.26 | 0.7 |
| Since 2020, 24h, linear | -0.31 | 0.42 | 1.5 |
| Since 2020, 24h, trees | -0.62 | -0.24 | 0.9 |
| ETF era, 4h, linear | -2.86 | -1.86 | 1.5 |
| ETF era, 4h, trees | -1.91 | -1.21 | 0.8 |
| ETF era, 24h, linear | -1.23 | -0.23 | 1.2 |
| ETF era, 24h, trees | -0.65 | 0.23 | 0.9 |

The change is positive every time but never significant, and the eight rows overlap, so they are not eight separate confirmations. Worth re-testing with more data; not worth trading.

Reproduce: `python research/build_data.py`, then `python research/btc_features.py`

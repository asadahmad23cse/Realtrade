# TradeVex terminal

Start it from this folder, then open http://127.0.0.1:8000

```powershell
.venv\Scripts\python.exe main.py --mode dashboard
```

Port 8000 can serve only one app. If another one (such as Alpha-Forge) already runs there, stop it first with Ctrl+C in its window. The first page waits about 15 seconds after a start, while the NSE files are read.

## What was wrong before

| Seen | Cause | Now |
|---|---|---|
| The portal didn't show this project's changes | Port 8000 was serving Alpha-Forge, a different folder (`trade/trade/Alpha-Forge`) | The title says TradeVex |
| Blank chart | Yahoo often sends the newest day without a close. That one missing number made the whole answer fail (HTTP 500), and the page said nothing | Unfinished bars are dropped. A failure shows its reason and a button |
| Signal "offline" | `/api/btc/signal` didn't answer within 25 seconds | The terminal doesn't use it |
| Terminals disagree | Bitcoin came from Binance, shares from Yahoo, and each app keeps its own paper account | One service, and every price shows its source and day |
| "HOLD, 50% confidence" | The old signal address invents this when data is missing | The quant terminal shows the model's real signal, or none. In place of a confidence figure it shows what followed the same signal before |
| Dead symbols | Zomato, Tata Motors, McDowell's and LTIMindtree changed symbol or stopped trading under it | Symbols come from the newest NSE file |

The old pages are kept at `/classic`.

## Quant terminal

Open it from the menu, or from the button on any share (`#/quant/RELIANCE`).

| Part | What it shows |
|---|---|
| Signal | BUY, SELL or HOLD from the project's factor model, its score, five factors with their weights, and what followed earlier signals in this share |
| Chart | Averages, Bollinger bands, VWAP on intraday bars, signal changes, stop and target, with RSI, MACD or the model's score below |
| Indicators | 22 readings for the bar length on the chart, plus five volatility measures |
| Volume and levels | Volume by price, earlier turning points, pivot points |
| Statistics | Return, risk, beta, trend tests (variance ratio, Hurst), a range of prices ahead, and market states from a hidden Markov model |
| Backtest | Four rules against holding the share, after charges and slippage, with every trade. A share still held has paid to buy but not to sell; "If sold" also takes off the sale. Only finished trades count as won or lost, and finished trades times the held one equals the line exactly |

Each day's signal uses only prices up to that close, and trades start at the next open. Tests check that later prices never change an earlier signal.

**The signal failed.** `research/console_signal.py` compared it across 683 traded shares, from February 2025 to December 2026. Shares marked BUY did 0.06% worse than the group over the next week, and a round trip costs 0.52%. The result is in `research_log/console_signal.json` and the trial log. Charges use today's rates for all years.

Left out from the old terminal: news and F&O, because no permitted source is connected (Yahoo's news request failed when tried), and "smart money", because daily files don't show who traded.

**Verdicts are calculated.** `src/research/verdicts.py` works out each study's verdict from the trial log every time. The log has 110 records: 1 plan, 90 distinct results and 19 repeats. A pass mark chosen after the result can reject a study but never approve it. Two typed-in sentences were wrong and are gone: two Bitcoin price patterns did stay significant, though that isn't a trading rule, and 8 of 24 Bitcoin models did end above zero after costs, none reliably.

## Where each number comes from

| Source | Used for | Limits |
|---|---|---|
| Saved NSE daily files | Scanner, daily and weekly charts, breadth, dividends and splits | No automatic updates until NSE gives written permission |
| Yahoo Finance | Indices, intraday charts, quarterly figures | Unofficial and delayed. Never used by the experiment |
| Paper trades | Signals & Trades, paper account, risk | Two simulated accounts, automatic and your own. See [signals.md](signals.md) |
| Experiment journal | Experiment page, journal | Opened read-only |

Freshness is worked out from the newest price's own date, never from the connection. The word "live" is never used, because no licensed real-time feed is connected.

## Rules the code keeps

- Addresses under `/api/terminal/` only read, except five under `desk/` that write to the paper record and accept only TradeVex's own pages. No page can place a real order, register, or change a limit.
- Before a decision point the server withholds returns, reactions, strong or ordinary groups by company, and Claude's scores. A test gives the experiment large gains, then large losses, and checks that the answers it compares are identical.
- Unknown is shown as "–", not zero.
- The browser may load files only from this computer. There is no outside script.
- Copied prompts contain no market prices.

## Choices that differ from the request

- **No confidence figure, and no order buttons.** The signal is shown with its failed market test beside it.
- **No sector exposure or sector filter for shares.** There is no licensed list of sectors. Yahoo's sector indices are shown instead.
- **No calendar of results dates.** It needs an allowed source.
- **Own chart instead of a library.** It has candles, line, volume, averages, zoom and a Nifty 500 comparison, but no drawing tools.
- **Bitcoin stays out of the menu.** Its code and old pages remain.

## Missing behind the pages

Rupee cash balance and settlement, manual paper orders, stored partial fills, daily account values against Nifty 500, and alerts outside the browser.

## Code

`src/dashboard/terminal/` holds `clock.py` (hours, freshness), `nse.py`, `yahoo.py`, `quant.py` (the quant terminal's calculations), `service.py` (what each page shows) and `routes.py`. The pages are in `src/dashboard/static/terminal/`, with no build step. Tests: `python -m unittest tests.test_desk tests.test_terminal tests.test_quant tests.test_verdicts tests.test_assistant`. Claude's read-only link is described in [claude.md](claude.md).

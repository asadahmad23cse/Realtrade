# Upstox check before registration

**Status: written and tested on invented answers. Never run against Upstox.**

The data readers were written from Upstox's documentation. This check finds out what Upstox really returns, on eight shares, while the rules can still change.

## What it can't do

- It can't place orders. Upstox describes the [Analytics Token](https://upstox.com/developer/api-documentation/analytics-token) as free, valid for one year and read-only.
- The script itself only allows GET requests to four Upstox data services and the public share list. Account, funds and order addresses are blocked.
- It never opens the experiment's journal, and saves no prices and no token.

## What Upstox's own pages say

Read on 2 January 2027.

- **Your use is allowed.** The [usage policy](https://upstox.com/developer/api-documentation/api-usage-policy/) permits storing market data, backtesting and paper trading for your own private use, without a separate exchange licence. Showing or passing the data to anyone else isn't allowed.
- **The token is enough.** The [Analytics Token](https://upstox.com/developer/api-documentation/analytics-token/) covers historical data, fundamentals, market information and news without a fixed IP address. Since June 2026 it can also read account data, but only if you register a fixed IP. Don't register one: this project doesn't need your account.
- **AI assistants: not confirmed yet.** So no Upstox price goes to Claude.

An Upstox developer also [answered](https://community.upstox.com/t/historical-candle-v3-delisted-companies-no-trade-minutes-update-timing-and-private-use/19464) that companies which stop trading lose their history, demergers aren't adjusted, and minutes without trades may be missing or flat.

Users report these, without an answer from Upstox yet. Each could affect the experiment:

| Report | Why it matters | How it is handled |
|---|---|---|
| The newest daily candle sometimes arrives [a session late](https://community.upstox.com/t/historical-candle-v3-daily-candle-arrives-one-session-late-for-some-instruments/19757) for some shares | The morning run needs yesterday's close | Three of the named shares are now in the sample. Repeat the check on three mornings |
| A few large dividends seem to be subtracted from older prices | The experiment adds dividends itself, so they could count twice | **Open.** Settle before registering |
| Candles stamped 15:30 and 15:35 since 7 December 2026 | They may be closing-auction trades | The rules use 09:15 to 15:30 only. The check prints how many extra bars it saw |

## Steps

1. See the plan. This contacts nothing: `python research/upstox_check.py`
2. Create the Analytics Token on Upstox's Developer Apps page.
3. Add it to `.env` yourself: `UPSTOX_ANALYTICS_TOKEN=...` Never paste it into a chat or commit it.
4. Between 08:00 and 09:10 on a trading day, run `python research/upstox_check.py --connect`. That is when the real daily command will run, so it also shows whether yesterday's prices have arrived by then.
5. Do the publication-time check below by hand.
6. Share the printed summary. It contains dates and counts only.

## What is checked

| Check | Needed before registering |
|---|---|
| Time of day | Run between 08:00 and 09:10 on a trading day. Otherwise it says to repeat |
| Shares | All eight are listed |
| Daily candles | 253 or more sessions, none missing, yesterday included |
| Corporate actions | Dividends, bonuses and splits are readable; compare two with the company's notices |
| Split handling | Prices are always adjusted or always raw, not a mixture |
| Minute candles | Passes the same completeness rules as the same-day test, and goes back to January 2022 |
| Index minutes | Nifty 500 complete for a full session and not frozen |
| Holidays | Same dates as our calendar. 29 October 2027 may show as special hours, which is expected |
| Publication times | By hand, see below |

`PASS` needs nothing. `REVIEW` needs a person. `FAIL` must be solved before registering. A failed minute or index check blocks only the same-day variants.

## Publication times

Upstox has no exchange publication time for results. Its [news service](https://upstox.com/developer/api-documentation/get-news) covers only the last seven days and gives article times. The experiment therefore needs another source.

For three companies that recently reported, open the exchange's announcement page in a browser and note:

1. The exact time shown, and whether it includes seconds.
2. Whether it is the time the company submitted or the time the exchange published. Use the published time.
3. How long it takes per company. A season needs at least 400.

Automated downloads from NSE still need NSE's written permission. Without an allowed source of times for about 400 companies a season, the experiment can't start.

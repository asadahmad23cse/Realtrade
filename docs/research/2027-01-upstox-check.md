# Upstox check before registration

**Status: written and tested on invented answers. Never run against Upstox.**

The data readers were written from Upstox's documentation. This check finds out what Upstox really returns, on five shares, while the rules can still change.

## What it can't do

- It can't place orders. Upstox describes the [Analytics Token](https://upstox.com/developer/api-documentation/analytics-token) as free, valid for one year and read-only.
- The script itself only allows GET requests to four Upstox data services and the public share list. Account, funds and order addresses are blocked.
- It never opens the experiment's journal, and saves no prices and no token.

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
| Shares | All five are listed |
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

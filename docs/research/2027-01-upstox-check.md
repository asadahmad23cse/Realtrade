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
| A few large dividends seem to be subtracted from older prices | The experiment adds dividends itself, so they could count twice | The new dividend checks settle this. **Not run on Upstox yet.** See below |
| Candles stamped 15:30 and 15:35 since 7 December 2026 | They may be closing-auction trades | The rules use 09:15 to 15:30 only. The check prints how many extra bars it saw |

## Are dividends counted twice?

The experiment adds each dividend to a trade's return. That is right only if Upstox leaves dividends inside older prices.

**The test.** NSE's own closing prices are never adjusted, and files up to 31 December 2026 are already on this computer. For ten shares, including all those named in the reports, the check compares five sessions on each side of every dividend since 2022. If Upstox's older prices are lower than NSE's by exactly the dividend, it was taken out. Splits are allowed for first. Nothing is downloaded from NSE.

**How far it was tested.** On NSE's real prices, with an invented Upstox answer:

| Invented answer | Result |
|---|---|
| Dividends left in, with or without split adjustment | REVIEW: 112 of 113 verified. IOC 30 December 2026 is too recent |
| All dividends subtracted, or removed as a percentage | FAIL |
| Only dividends of ₹9 or more subtracted | FAIL, and they are named |

**What counts as verified.** Both dividend checks use the same rule. It was written before any Upstox answer was seen.

| Result | When |
|---|---|
| PASS, "VERIFIED" | Every dividend NSE published for the ten shares since 31 January 2022 is verified. Nothing is missing, unresolved or left out |
| REVIEW, "PARTIAL" | Nothing is proven wrong, but something wasn't verified. Each missing or unresolved dividend is named with its reason |
| FAIL | A dividend was taken out of older prices, or is missing after Upstox's first record for that share, or a share has none at all |

Also never a PASS: a share missing at Upstox or in the NSE files, NSE files older than 30 days, or a missing year. Earlier versions passed when only the newest dividend was supplied, and when some dividends couldn't be judged. A review found both.

**Two exceptions are known now, so the best result to expect is REVIEW:**

| Dividend | Why | How a person settles it |
|---|---|---|
| IOC, 30 December 2026 (handling) | The saved NSE files end a day later; five sessions are needed | Accept if all others are kept |
| ITC, 30 May 2023 (records) | NSE's line says "DIV- 6.75 SPLDV- 2.75", which the reader can't add up | Accept if Upstox shows ₹9.50 in total |

Accept nothing else without finding the cause first. Write down who accepted it and why before registering.

**How much it could matter.** Among the 500 most traded shares in 2024-2026, 7.9% of 20-session periods contain a dividend, with a median of 0.4% of the price and more than 2.2% in one of twenty. Averaged over all periods it is 0.07%, and up to 0.15% in August. So the average error would be small next to the 0.5% trading cost, but single trades could be wrong by several percent.

**What to do with the answer:**

- **PASS, or REVIEW with only the two exceptions above:** adding dividends is right. Repeat once after a month, because Upstox may adjust later.
- **FAIL:** don't register. Either Upstox confirms how to get unadjusted prices, or the rules change in a new version with its own review.
- **REVIEW with anything else:** don't register yet. Send the listed shares and dates to Upstox and ask how each was handled.

**Also corrected.** Our reader of NSE's bulletins missed dividends written as "DV" and the second of two amounts, such as "RS 75 & 25" (41 lines since 2012). Another 1.9 thousand lines, mostly before 2023, mention a dividend without a readable amount; the records check marks these for a person instead of assuming zero. The earlier share selection studies used the old reader and were not run again. Their verdicts were failures, and the missed dividends are a small part of all returns.

## Steps

1. See the plan. This contacts nothing: `python research/upstox_check.py`
2. Create the Analytics Token on Upstox's Developer Apps page.
3. Add it to `.env` yourself: `UPSTOX_ANALYTICS_TOKEN=...` Never paste it into a chat or commit it.
4. Between 08:00 and 09:10 on a trading day, run `python research/upstox_check.py --connect`. That is when the real daily command will run, so it also shows whether yesterday's prices have arrived by then.
5. Do the publication-time check below by hand.
6. Share the printed summary. It contains dates and counts only.
7. Run it again on two more trading mornings, to see whether yesterday's prices always arrive in time.

## What is checked

| Check | Needed before registering |
|---|---|
| Time of day | Run between 08:00 and 09:10 on a trading day. Otherwise it says to repeat |
| Shares | All eight are listed |
| Daily candles | 253 or more sessions, none missing, yesterday included |
| Corporate actions | Dividends, bonuses and splits are readable; compare two with the company's notices |
| Split handling | Prices are always adjusted or always raw, not a mixture |
| Dividend records | Every dividend NSE published is also at Upstox, with the same date and amount |
| Dividend handling | No dividend was taken out of older prices |
| Minute candles | Passes the same completeness rules as the same-day test. Older minutes are looked at for one share only |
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

# Upstox's daily prices, on trial

TradeVex can read daily prices from Upstox and compare them with Yahoo's and NSE's. **Paper trading doesn't use them.** They are kept apart, and a failure can't delay or change a scan.

## Switch it on

1. In the Upstox developer page, open Analytics and create the free read-only token. It lasts a year and can't place orders.
2. Put it in `.env` yourself: `UPSTOX_ANALYTICS_TOKEN=...`. Never paste it into a chat.
3. In `config.yaml`, set `upstox: true` under `prices`. Restart TradeVex.

Without step 3 nothing connects, even if the token is there.

## What happens

- **After 18:00 on a trading day:** the prices of the 500 most traded shares and of those held on paper are read in a few requests. Yahoo's prices for the same day are kept beside them.
- **One session later:** the same day is read again from Upstox's history, so later corrections show up.
- **If it fails:** it tries again every 15 minutes, up to 8 times, and shows one Windows notification a day. An evening on which the computer was off can't be recovered for the trial, and the report counts it.

The prices are in `data/upstox_daily.db`. The first reading is kept and never replaced. Upstox allows private use but no sharing, so the file stays out of Git and Claude can't read it through TradeVex.

## See the result

```powershell
.venv\Scripts\python.exe -m src.desk.compare
```

Upstox may replace Yahoo only when all of this holds:

- **10 usable sessions.** A session counts only if at least 400 shares were asked for and NSE's file has at least 95% of them.
- **Close together.** The newest 10 usable sessions lie within 12 trading days.
- **At least 99% agreement** for opens, highs, lows and closes, each on its own, within 0.1% or one paisa. A price that only one of them has counts as wrong.
- **A person has looked at every listed point.** The report lists all of them.

## When a price is refused

These are never saved as that day's price. The report gives the reason:

- the quote belongs to another day, or the share's last trade does, as with a suspended share
- the quote names another share, or Upstox and NSE give different ISINs. After a split the ISIN can change, and this passes once newer NSE files are there
- most shares' last trades are before 15:00, so the quotes stopped during the day. Then the whole reading is refused
- a price is missing or impossible

Agreement with Yahoo proves nothing, because Yahoo's close is often an estimate. So this needs NSE's daily files for the trial days, added by you in an allowed way. TradeVex doesn't download them.

## Brokers' charges

```powershell
.venv\Scripts\python.exe -m src.desk.compare --fees
```

This shows what the recorded paper trades would cost at Zerodha and Upstox. The paper results themselves keep Zerodha's charges, because changing them halfway would spoil the record. Upstox's ₹10 rate for API orders ended on 31 December 2026, and no rate for 2027 was found. The rates are in `src/risk/broker_fees.py`.

## Not known yet

Only a real connection can show these, so all tests used invented answers:

- whether the evening quote is already the official close, also for shares that close in the auction
- whether the quotes stay available until the next morning
- whether older prices change after a split

## Before the first connection

1. Upstox has approved the account, and the read-only Analytics token is in `.env`. Not an order token.
2. The Windows clock is synchronised, and at least 20 GB of disk space is free.
3. A backup of `data/signal_ledger.db` exists.
4. Between 08:00 and 09:10 on a trading day, `research/upstox_check.py --connect` shows no FAIL, and every REVIEW has been looked at. It doesn't test the evening quotes.
5. `upstox: true` is set, and TradeVex was restarted outside market hours.
6. After 18:00 the report shows one reading of about 500 shares. If it shows none, `data/tradevex.log` gives the reason. Set it back to `false` if the reason isn't clear.
7. NSE's daily files for the trial days are added in an allowed way. Without them no session counts.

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

- 10 sessions could be compared with NSE's official closes
- at least 99% of those closes are within 0.1%, or one paisa for cheap shares. A share without an Upstox price counts as wrong
- a person has looked at every listed difference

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

# Signals and paper trades

TradeVex checks the 500 most traded NSE shares after each session, records every signal and follows each one to its end. It is paper only. No rule here has been proven.

## The daily run

1. After 18:00 on a trading day the app reads the day's prices: NSE files where they exist, Yahoo after that. If Yahoo lacks an official close, the last 5-minute price is used and marked as an estimate.
2. Three rules, fixed in `src/desk/rules.py`, look at each share: 52-week breakout, uptrend pullback and momentum leaders (month end only).
3. Every signal is written to `data/signal_ledger.db` with its price plan. The risk engine then accepts or refuses paper money, and the reason is saved.
4. Accepted signals are bought at the next official open, unless it opens below the stop, too far above the signal, or locked at a price limit.
5. Each trade ends at its stop, target or time limit. When one day touches both stop and target, the stop counts.

Refused signals are followed too, without money. Otherwise the results would only describe the trades the account had room for.

The app must be open for this. If it is closed overnight, the signals it finds later are saved as "found too late". They get no money and don't count as evidence.

## What keeps it honest

- The record is a hash chain. A changed or deleted line shows on every page as an alert, and scanning stops.
- A rule can't change without a new version number, so results of different rules never mix.
- Results include India's delivery charges and taxes, 0.15% slippage each way and the demat fee.
- Results are compared with the average of the studied shares over the same days.
- Fewer than 30 finished signals show no averages.
- A share with an unexplained move above 25% in the past year gets no paper money, because the files may miss a split or demerger.

## Did the rules work before?

`research/signal_replay.py` ran them on 2013-2026. None passed. The mark, set before the run, was to beat the average share after costs with t above 3, both before and after 2020.

| Rule | Signals | Against the average share | t |
|---|---|---|---|
| Uptrend pullback | 17,868 | -0.15% | -1.8 |
| 52-week breakout | 5,491 | -0.18% | -1.2 |
| Momentum leaders | 4,924 | +0.61% | 2.0 |

So they run as an experiment. Before a person may even consider trusting one, new signals must reach 100 finished trades in 12 different months, ahead of the average share with t above 3. The app never turns a rule into a recommendation by itself.

Left out on purpose:

- The Quant terminal's BUY signal, which failed its own market test.
- Buying after a jump on high volume, because its results would hint at the hidden outcome of the results experiment.
- Short selling, because shares can't be sold short overnight in the cash market.

## Your own paper trades

"Paper trade" on most pages records your own idea in a separate account. The server sizes it, the same risk limits apply, and it is bought at the next open. It can't be dated back or edited. Automatic trades can't be closed by hand, because that would spoil the test.

## Claude

Claude can check public news and filings that the rules can't see. Its view is saved before the open, can't be changed, and is scored later. It changes no trade, size or limit.

- **Copy and paste (works now):** Signals & Trades > Claude's view. Copy the question, paste it into Claude, paste the answer back. Points without an https source and a date are dropped.
- **Direct call (off, never tried against the real service):** needs the `anthropic` package, your own sign-in and `claude.automatic: true` in `config.yaml`. Each question costs money. `daily_calls` is the daily limit. A call is only made when you press the button.

The question holds share names, rule descriptions and dates. Prices, results and the account are never in it.

## Limits

- Yahoo is unofficial and can be late or wrong. It is never used by the results experiment.
- Results dates have no allowed source, so a signal can come just before a company's results.
- Partial fills and next-day settlement aren't simulated.
- Writing needs a request from TradeVex's own page. The app has no login, so keep it on this computer.

## Settings in `config.yaml`

- `signals.automatic`: scan after each session while the app is open.
- `claude.automatic`, `claude.daily_calls`: the direct call.
- `risk`: the limits for both paper accounts.

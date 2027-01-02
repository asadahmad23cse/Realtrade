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

## When a price is missing

- **On the purchase day:** the purchase waits up to 5 sessions for the price, then ends as "not bought". If NSE's own file has no trade that day, it ends at once.
- **While a share is held:** a sale isn't recorded past a missing day until that price comes, because the stop may have been reached then. After 5 sessions the sale is recorded, marked doubtful, and left out of the results.
- **Restated prices:** if Yahoo moved all old prices of a held share by one small ratio, as after a rights issue, its new prices are still used. It gives no new signal.
- A paper trade without a price raises an alert, because its stop can't be watched.

## The total-loss stop

New purchases stop once an account falls 10% below its highest value (`risk.max_total_drawdown_pct`). Trades already open still end by their rules. A recovery doesn't lift the stop. Only a person can, after looking at the losses:

```powershell
.venv\Scripts\python.exe -m src.desk.review auto "what I found and why I go on"
```

Use `manual` for your own account. The reason stays in the record, and losses are then counted from that day's value.

## Running unattended

- **Start:** `powershell -ExecutionPolicy Bypass -File scripts\install_start.ps1` registers the Windows task "TradeVex paper". At sign-in it starts a small supervisor, which starts the app. If the supervisor ends, Windows starts it again within 5 minutes.
- **Frozen app:** every 30 seconds the supervisor asks the app for an answer. After 3 failures in a row, or if the daily job hasn't moved for 45 minutes, it stops the app and starts a new one. A slow start gets 10 minutes, and time asleep doesn't count. It only stops the process it started. Another program on the port, or a TradeVex you started yourself, is left alone and reported.
- **No duplicates:** one supervisor per port, and only one TradeVex can write the record. A second copy can show pages but records nothing.
- **Alerts:** Windows notifications. Late prices are told only after 2 hours. Nothing leaves this computer.
- **Logs:** `data/tradevex.log` and `data/supervisor.log`.
- The computer must be on, signed in and awake.

## When the record is missing or wrong

The record is copied to `signals.backup_folders` as soon as it grows. Each copy is checked, and none is overwritten or deleted. Before every scan and every own trade, the record must hold everything its copies hold. Trading stops, and nothing is written, if the record:

- is missing, empty, unreadable or altered
- is shorter than a copy, or a different record
- has no checked copy at all to compare it with

Look first, then choose. Each step needs the fingerprint that `status` shows and a written reason, which stays in the record:

```powershell
.venv\Scripts\python.exe -m src.desk.recover status
```

- `restore --copy NAME --confirm FINGERPRINT "what happened"` puts a copy back. The file it replaces is kept beside the copies.
- `adopt --confirm FINGERPRINT "why"` goes on with the present record although copies are missing or differ.
- `new "why"` begins an empty record, also on a new computer. It is refused while a checked copy exists.

An open app goes on by itself within 15 minutes. If the record and every copy were replaced together by someone, this can't notice it. Keep one copy on another disk.

## What keeps it honest

- The record is a hash chain. A changed or deleted line shows on every page as an alert, and scanning stops.
- A rule can't change without a new version number, and each version has its own results and pass mark. The record also keeps a fingerprint of the calculations. After a silent edit, scanning stops.
- Results include India's delivery charges and taxes, 0.15% slippage each way and the demat fee.
- Results are compared with the average of the 500 most traded shares on the signal day, over the same days. Both sides include dividends.
- Fewer than 30 finished signals show no averages.
- A share with an unexplained move above 25% in the past year gets no paper money, because the files may miss a split or demerger.

## What counts as evidence

Prices on the day are provisional. Yahoo is unofficial, and its last close is often an estimate. So every automatic signal has a standing:

| Standing | Meaning | Counts for the rule |
|---|---|---|
| Provisional | Not checked yet | No |
| Confirmed | NSE's own files give the same signal, with a close within 1% of the one used | Yes, with the result at NSE's prices |
| Exploratory | NSE's files don't confirm it, or a demerger makes the result unusable | No |
| Not bought | At NSE's prices it couldn't have been bought | No |
| Too late | Found after the market had opened | No |

The check runs by itself once `data/research/nse` and `data/research/nse_actions` cover the signal's whole time limit without a gap. TradeVex never downloads these files, because NSE's terms don't allow it without permission. Until you add them by an allowed way, nothing counts. Signals can be checked months later, so nothing is lost by waiting.

The result of the day is never edited. The check is a new line in the record, written once. The paper account keeps the prices of the day.

Before a person may even consider trusting a rule, one version of it needs all of these:

- 100 confirmed signals, each with a fair comparison
- 12 different months among them
- at most 25% of them from one month
- an average above the average share after costs, with t above 3

The first version of this mark counted signals without a comparison, and one lucky month could pass it. It was tightened on 2 January 2027, before any signal had ended. Looking every month for five years still gives a rule without skill about a 2.5% chance to pass once. That is why passing only allows a review.

## Did the rules work before?

`research/signal_replay.py` ran them on 2013-2026. None passed. The mark, set before the run, was to beat the average share after costs with t above 3, both before and after 2020.

| Rule | Signals | Against the average share | t | Run 1, with errors |
|---|---|---|---|---|
| Uptrend pullback | 17,745 | -0.18% | -2.2 | -0.15%, t -1.8 |
| 52-week breakout | 5,499 | -0.26% | -1.7 | -0.18%, t -1.2 |
| Momentum leaders | 4,942 | +0.44% | 1.4 | +0.61%, t 2.0 |

So they run as an experiment. The app never turns a rule into a recommendation by itself.

These are the results of run 2. Run 1 had these errors, which are now corrected. The rules and the pass mark didn't change.

- The average share earned no dividends, but the trades did. That favoured the rules.
- The ₹20 minimum was judged in today's shares, so a later split hid old signals that were really allowed (63 companies, 1% of the days).
- Shares with a demerger stayed in the average as if they had crashed, which favoured the rules.
- Shares under restricted trading were included, although the daily scan leaves them out.
- At the end of the data, trades that ended quickly counted while slower ones didn't.

Run 2 also ignores a stated dividend above 20% of the price unless the price really fell. The files have no such case among the studied shares, so this changed nothing.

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
- `signals.backup_folders`: where the record is copied. Add a folder on another disk.
- `risk`: the limits for both paper accounts. Each change is written to the record.

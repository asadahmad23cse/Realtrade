# Secondary variant S: same-day reaction

**Status: built, not registered, not run on real data.** Its rules are part of `DESIGN`, so they lock together with the main experiment.

## Why it is separate

The main rule waits for the first full session after results. When results come out at 13:00, it ignores the rest of that day, where much of the reaction may happen. Variant S adds that part. It is secondary: whatever it shows, it can't turn a failed main result into a pass.

## Two starting points, because neither is perfect

| | S (starts before) | S_after (starts after) |
|---|---|---|
| Starting price | Last trade in the last one-minute bar that had **ended** by publication | First trade in the first one-minute bar that **began** after publication |
| Includes moves from before the announcement? | **Possibly.** Trades between the end of that bar and the announcement are counted | No, if the exchange's time is right |
| Misses part of the reaction? | No | **Yes.** Everything up to the start of that bar, often the sharpest part |

Example: results come out at 13:00:50. S starts from 13:00:00, so an early leak in those 50 seconds counts as a reaction. S_after starts at 13:01:00 and misses the first 10 seconds.

An earlier version of this page said S excluded every move before the announcement. That was wrong: one-minute bars can't show it. S_after was added as a check on S. If the two disagree, the same-day result isn't reliable.

## What is saved for each event

- The starting bars and both starting prices
- `gap_seconds`: from the end of the earlier bar to publication, where a leak could be counted
- `base_age_seconds`: the youngest and oldest the earlier price can be, since a bar doesn't show when its last trade happened
- `missed_seconds`: from publication to the later start
- `time_uncertainty_seconds`: 59 if the exchange's time shows no seconds, otherwise 0. The later start then waits for the next full minute.

## Rules

| Item | Rule |
|---|---|
| Applies to | Results published from 09:15 up to 15:30 on an NSE session |
| Time | Only the exchange's own publication time (`time_source` is `exchange`) |
| Oldest starting price (S) | The bar ended at most 15 minutes before publication |
| Longest wait for a trade (S_after) | 15 minutes after publication |
| Same-day move | Starting price to that day's last trade |
| Market | Nifty 500. S uses its last ended minute; S_after uses the same minute as the share. |
| Reaction | Same-day move combined with the next full session, minus the market over the same period |
| Strong | At least +4% in the first season; then the previous season's top 20% of that variant's reactions |
| Trade | Same as the main rule: same entry, exit and costs |
| Results outside market hours | Identical to the main rule, apart from the variant's own "strong" bar |

## When data is missing

If the time is unreliable, minutes are missing, or there was no trade close enough, the event is **unknown** for that variant. It is left out and counted in the report, never guessed. The main rule is unaffected.

## Measurement

The same calculation as the main result, shown only at the same decision points, with the wider secondary range (eight comparisons).

## Limits

- The exchange's time is when the notice appeared there. News may reach some traders earlier, and neither starting point can detect that.
- The market comparison joins two measures: Nifty 500 for the same-day minutes, and the average of the 500 companies for the full session.
- The one-minute price reader follows Upstox's documentation but hasn't run on a real account.
- Leaving out events with no trade nearby favours busier shares.

# Secondary variant S: same-day reaction

**Status: built, not registered, not run on real data.** Its rules are part of `DESIGN`, so they lock together with the main experiment.

## Why it is separate

The main rule waits for the first full session after results. When results come out at 13:00, it ignores the rest of that day, where much of the reaction may happen. Variant S adds that part. It is secondary: whatever it shows, it can't turn a failed main result into a pass.

## Rules

| Item | Rule |
|---|---|
| Applies to | Results published from 09:15 up to 15:30 on an NSE session |
| Time | Only the exchange's own publication time (`time_source` is `exchange`) |
| Starting price | Last trade in a one-minute bar that had **ended** by publication, at most 15 minutes old |
| Same-day move | Starting price to that day's last trade |
| Market | Nifty 500 over the same minutes |
| Reaction | Same-day move combined with the next full session, minus the market over the same period |
| Strong | At least +4% in the first season; then the previous season's top 20% of this variant's reactions |
| Trade | Same as the main rule: same entry, exit and costs |
| Results outside market hours | Identical to the main rule, apart from its own "strong" bar |

The bar running at publication may contain trades from before the announcement, so it is never used as the starting price. Any price move before the announcement is therefore excluded.

## When data is missing

If the time is unreliable, minutes are missing, or there was no recent trade, the event is **unknown** for this variant. It is left out and counted in the report, never guessed. The main rule is unaffected.

## Measurement

The same calculation as the main result, shown only at the same decision points, with the wider secondary range (seven comparisons).

## Limits

- The market comparison joins two measures: Nifty 500 for the same-day minutes, and the average of the 500 companies for the full session.
- The one-minute price reader follows Upstox's documentation but hasn't run on a real account.
- Leaving out events with no recent trade favours busier shares.

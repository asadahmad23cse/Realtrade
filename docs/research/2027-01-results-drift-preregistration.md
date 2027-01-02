# Registration: do strong reactions to results keep going?

**Status: built, not yet registered.** It becomes fixed when `python research/results_drift.py register` writes these rules to the journal, before the first event. The exact values are in `DESIGN` in `src/experiment/results_drift.py`. If they change afterwards, every command refuses to run.

This is a paper experiment. It cannot place orders.

## Hypothesis

Liquid Indian stocks with the strongest market reaction to quarterly results earn more over the next 20 sessions, after costs, than other companies reporting in the same season.

## Rules

| Item | Rule |
|---|---|
| Companies | The 500 most traded NSE shares over the previous 126 sessions, fixed before each season |
| Event | First publication of quarterly results, with its exact time |
| Reaction | Return in the first full session after publication, minus the 500-company average |
| Strong | At least +4% in the first season; then the previous season's top 20% |
| Trade | Buy at the next open, sell at the open 20 sessions later |
| Costs | Real charges, plus 0.15% slippage a side. The flat demat fee assumes a ₹50,000 trade. |
| Deadline | A decision or score written after 09:15 on the next weekday never counts |
| Company stops trading | Sold at the first open within 20 more sessions, otherwise a 30% loss |
| Price jump above 15% overnight | Waits for a person to confirm whether it was a split or bonus |

## Arms

| Arm | Chooses |
|---|---|
| **C (primary)** | Every strong reaction |
| C2 | Strong reactions among 30 covered companies |
| D | C, if 12-month momentum (skipping the last month) is above the median |
| E | C, if Claude scored the results 4 or 5 |
| F | Claude's own picks, using outside tools only |
| R | As many random companies as C chose that day |

## Measurement

**Primary:** arm C's average return after costs, minus the average return of the season's other reporters before costs.

The 95% range is the wider of two: resampling whole result weeks, and the spread between seasons. Secondary arms use 99% ranges and cannot rescue the primary result.

| When | Decision |
|---|---|
| After 2 seasons | Stop if the advantage is below -1%. No figures are shown. |
| After 4 seasons | **Pass:** at least +1%, range above zero, still positive at double slippage and without the 10 best events. **Fail:** zero or less, or range entirely below +1%. Otherwise continue unchanged. |
| After 8 seasons | Same test, then stop |

Until a decision point, `report` shows only counts, so nobody can react to a lucky or unlucky start.

## What the test can and can't detect

Simulated with 500 reporters a season, 10% stock-level noise and strong-reaction stocks that partly move together:

| True advantage after costs | Chance of a pass at 4 seasons | At 8 seasons |
|---:|---:|---:|
| About -0.5% (no edge before costs) | 0.4% | 0% |
| +1% | not simulated | 22% |
| +2% | 28% | 70% |
| +3% | 54% | not simulated |

**This is weaker than the approved draft said.** The draft claimed one year could reliably detect 2%. Resampling weeks alone let pure luck pass up to 12% of the time when strong stocks moved together heavily, so the range was widened before registration.

## Left for later

- **Arms A and B** (index funds and top-30 momentum) and the 20-slot portfolio with sector limits. They can be calculated afterwards from saved decisions and prices, and don't affect the primary result.
- **Claude's 98% accuracy check** on 100 filings, which needs a person.

## Known limits

- Dividends are ignored for every company.
- A bonus or split that moves the price by less than 15% is not caught automatically.
- If results come out during market hours, that day's move is not part of the reaction.
- The price reader follows Upstox's documentation but has not run against a real account.

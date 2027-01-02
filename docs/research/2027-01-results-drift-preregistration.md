# Registration: do strong reactions to results keep going?

**Status: built, not yet registered.** It becomes fixed when `python research/results_drift.py register` writes these rules to the journal, before the first event. The exact values are in `DESIGN` in `src/experiment/results_drift.py`. If the rules, the calculation code or a registered tax rate change afterwards, every command refuses to run. A code correction needs `amend` with a reason, which every report then shows. A rule can't be amended.

Version 4 (January 2027) corrects earlier versions after three independent reviews. Nothing had been registered under them.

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
| Deadline | A decision or score written after 09:15 on the next NSE session never counts |
| Trading days | NSE circular [NSE/CMTR/78111](https://nsearchives.nseindia.com/content/circulars/CMTR78111.pdf) for 2027. A year without a circular is an error, and so is any mismatch with the prices. |
| Dividends, bonuses, splits | Included in every company's return, from Upstox's corporate actions. The price shows whether it was already adjusted. |
| Company stops trading | Sold at the first open within 20 more sessions, otherwise a 30% loss |
| Unexplained jump above 15% overnight, rights issue, demerger or unclear split | Waits for a person to confirm |

## Arms

| Arm | Chooses |
|---|---|
| **C (primary)** | Every strong reaction |
| C2 | Strong reactions among 30 covered companies |
| D | C, if 12-month momentum (skipping the last month) is above the median |
| E | C, if Claude scored the results 4 or 5 |
| F | Claude's own picks, using outside tools only |
| S | Same as C, but the reaction also counts the move after a market-hours announcement ([rules](2027-01-results-drift-same-day.md)) |
| S_after | A check on S that starts after the announcement |
| R | As many random companies as C chose that day |

## Measurement

**Primary:** arm C's average return after costs, minus the average return of the season's other reporters before costs.

The 95% range is the wider of two: resampling whole result weeks, and the spread between seasons. Secondary comparisons use 99.4% ranges (5% shared by eight) and cannot rescue the primary result.

**Net against gross is intentional.** The question is whether buying these shares beats leaving the money where it is, and only the strong group is traded. This is the stricter choice. The report also shows the result with the same costs for both groups and with no costs. Both are higher by roughly the round-trip cost, and neither can change the decision.

## Minimum evidence

Every season must qualify by itself, or the answer is **insufficient evidence**:

| Needed in each season | Minimum | Why |
|---|---:|---|
| Strong reactions with a finished trade | 40 | With 10% noise per trade, four seasons give a standard error of 0.8%, below the 1% hurdle |
| Other reporters | 100 | The comparison group adds little noise of its own |
| Weeks containing strong reactions | 4 | One eventful week can't stand for a season |
| Companies recorded | 80% of the 500 | Nobody can leave out awkward results |
| Recorded events without a usable result | At most 10% | Missing data can't decide the answer |

These checks use counts only, never returns. A season that fails is not counted, and the experiment continues. It stops after 10 calendar seasons at the latest.

| When | Decision |
|---|---|
| After 2 counted seasons | Stop if the advantage is below -1%. No figures are shown. |
| After 4 counted seasons | **Pass:** at least +1%, range above zero, still positive at double slippage and without the 10 best events. **Fail:** zero or less, or range entirely below +1%. Otherwise continue unchanged. |
| After 8 counted seasons | Same test, then stop |

**Decisions are taken in order, and the first final one stands.** If the two-season check says stop, strong later seasons can't reverse it, even if nobody ran `report` in between. A pass is final too. `daily` and `report` write each finished season and each decision to the journal. Later data, corrected code or more seasons can't change them. After a final decision, no new season can be added.

If 10 calendar seasons pass without a final decision, the experiment ends as insufficient evidence.

Until a decision point, `report` shows only counts, so nobody can react to a lucky or unlucky start.

## What the test can and can't detect

Recalculated in January 2027 with the same stopping function as the real report. The pass rates did not change, because the simulation already stopped in order:

| True advantage after costs | Pass at 4 seasons | Pass by 8 | Too little evidence |
|---|---:|---:|---:|
| no edge before costs | 0.6% | 0.8% | 0.0% |
| no edge after costs | 2.1% | 3.9% | 0.0% |
| no edge after costs, strong stocks independent | 1.7% | 2.1% | 0.0% |
| no edge after costs, strong stocks move together a lot | 2.0% | 4.0% | 0.0% |
| no edge after costs, edge varies 2% by season | 2.5% | 4.5% | 0.0% |
| no edge after costs, fat tails | 2.1% | 4.0% | 0.0% |
| +8% in the first season only | 0.2% | 0.3% | 0.0% |
| +1% | 9.2% | 27.8% | 0.0% |
| +2% | 30.5% | 72.5% | 0.0% |
| +3% | 55.1% | 95.1% | 0.0% |
| +4% | 75.9% | 99.8% | 0.0% |
| +2%, strong stocks independent | 67.0% | 99.1% | 0.0% |
| +2%, edge varies 2% by season | 17.9% | 46.7% | 0.0% |
| +3%, only 9% of reactions strong | 42.5% | 71.8% | 18.6% |
| +3%, only 6% of reactions strong | 0.0% | 0.0% | 99.9% |

Unless stated, strong stocks partly move together (1.2% monthly). Assumptions, seeds, every result and the code fingerprint are in [results_drift_power.json](../../research_log/results_drift_power.json). `python research/results_drift_power.py --check` repeats the run exactly and takes about 8 minutes. With 2,000 runs, a 4% rate is accurate to about ±0.9 points; with 1,000 runs, a 50% rate to about ±3.

**What this means:** a useless strategy passes about 2-4% of the time over two years. A real +2% advantage is usually missed after one year, so an inconclusive result at four seasons says little. The simulated returns are synthetic: these figures describe the test, not the market.

## Left for later

- **Arms A and B** (index funds and top-30 momentum) and the 20-slot portfolio with sector limits. They can be calculated afterwards from saved decisions and prices, and don't affect the primary result.
- **Claude's 98% accuracy check** on 100 filings, which needs a person.

## Known limits

- **No real data yet.** The readers for prices, minutes and corporate actions follow Upstox's documentation but have not run on a real account.
- Results published during the closing auction (about 15:30 to 15:50) may already move that day's closing price. The main rule starts from that price, so it can miss part of the reaction.
- Dividends recorded with a wrong amount or ex-date would pass unnoticed. The report shows the result without dividends, so a large effect is visible.
- A bonus or split that Upstox doesn't list and that moves the price by less than 15% is not caught.
- A dividend and a share change during the same trade always wait for a person, because it is unclear which shares the dividend was paid on.
- The 12-month momentum of the other 499 companies (arm D only) is not corrected for splits.
- A company that stops trading counts as a 30% loss. That is an assumption.
- NSE can add holidays during the year. Prices then disagree with the calendar and `daily` stops until the new circular is added. A day missed this way can make decisions late.
- The fingerprint catches accidental or quiet edits. Someone who controls the computer could rebuild the whole journal, so the weekly upload of its heads matters.
- Eight seasons cover two years. That may contain only one kind of market.

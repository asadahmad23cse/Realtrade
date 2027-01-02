# Daily guide: results experiment

Everything is on paper. Use PowerShell in the project folder.

## Set up once

1. In your Upstox developer page, create an **Analytics Token** (read-only, valid one year).
2. Add it to `.env` yourself and never share it: `UPSTOX_ANALYTICS_TOKEN=...`
3. Register the rules: `python research/results_drift.py register`

To practise every step on invented data, run `python research/rehearsal.py`. It takes two to three minutes and never touches the real journal.

You can follow progress on the portal under **Results Experiment**. It is view-only.

Before registering, run the [Upstox check](2027-01-upstox-check.md). Its answers may still change the rules, which is impossible afterwards.

## Before each season

Run this after the quarter ends and before results start. It takes about 35 minutes because of Upstox's request limits.

`python research/results_drift.py universe 2026-12-31`

Results published before this step finishes are refused.

## Each evening in results season

Save new announcements as a CSV file, then run `python research/results_drift.py events results.csv`

```csv
symbol,period,published_at,source,link,time_source
EXAMPLE,2026-12-31,2027-01-14T18:05:00+05:30,exchange filing,https://...,exchange
```

- Use the time the exchange published the results, not a news article's time.
- Include **every** company that reported, good or bad. Adding only interesting ones ruins the test.
- Copy the time exactly as the exchange shows it. Write `13:00` if it has no seconds; never add `:00`.
- Write `exchange` under `time_source` only when the time comes from the exchange's own notice. Otherwise leave it empty: the event still counts for the main test.
- Rows with only a date are refused.
- At least 400 of the 500 companies must be recorded, or the season doesn't count.

To include Claude, run its scores file with `scores` ([instructions for Claude](2027-01-results-drift-claude-prompt.md)). Arm F uses `picks` with a list of `event_id`, `reason` and `model`, from a separate chat that has not seen this project.

## Each trading morning, 08:00 to 09:10

`python research/results_drift.py daily`

It downloads prices, locks yesterday's decisions and records finished trades. A missed morning makes those events late, and they are excluded. Keep running it until `report` shows nothing waiting.

## When an event needs review

`report` lists it. Check the exchange notice, then record the number of shares held after for each one held before, and the ex-date:

`python research/results_drift.py resolve "2026-12-31|EXAMPLE" 2 2027-02-03 "1:1 bonus, exchange notice"`

Use `1` if it was a genuine price move. Add `--dividends 3.5` only if the recorded dividend per share is wrong.

## Trading calendar

`src/experiment/nse_holidays.json` holds NSE's 2027 holidays. Each December, add the next year from NSE's circular. If NSE announces an extra holiday or a weekend session, add it with the circular's number. `daily` stops with a clear message if the calendar and the prices disagree.

## If the code needs a correction

After registration, any edit to the calculations blocks every command. Commit the correction, then record why:

`python research/results_drift.py amend "Corrected the exit date for suspended shares"`

Every later report shows that reason.

## Proof that nothing was changed

Each command adds a fingerprint to `research_log/results_drift_heads.txt`. Commit and push that file at least weekly: GitHub's copy then shows the history existed by that date. It contains no prices or company names.

The journal itself is `data/experiment/results_drift.db`. It is never committed, because Upstox data must stay private. Copy it to a second disk weekly.

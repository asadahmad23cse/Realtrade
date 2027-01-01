# Research rules

1. Data is used only from the time it was known. A failed source raises an error; it never becomes a neutral value.
2. Trades happen at the next open, with costs on both sides.
3. Every trial, including failures, goes into `research_log/experiments.jsonl`.
4. Rules are fixed before the final years are opened. 2020-2026 has now been seen for Indian stock selection, so new selection ideas need paper trading as their final test.
5. Live trading stays disabled in code (`LIVE_TRADING_ENABLED = False` in `src/execution/broker.py`).

Reports: [Indian stock selection](2027-01-india-selection.md) · [Bitcoin inputs](2027-01-btc-inputs.md)

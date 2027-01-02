# Claude and TradeVex

Claude can read selected TradeVex records through a small read-only MCP server, `src/assistant/server.py`. It can't trade, change, register or run anything.

```
You ask Claude  ->  tradevex MCP server (this computer)  ->  TradeVex on port 8000
```

## Set it up

1. Start TradeVex from this folder and leave it running: `.venv\Scripts\python.exe main.py --mode dashboard`
2. Open **this folder** (the one containing `.mcp.json`) in Claude Code and approve the `tradevex` server when asked.
3. Try: "Use TradeVex to explain why the quant signal failed."

For ordinary chats in the Claude desktop app, add this to `claude_desktop_config.json` (Settings, Developer, Edit config) with your own folder, then restart the app:

```json
{
  "mcpServers": {
    "tradevex": {
      "command": "C:\\path\\to\\Trading\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\Trading\\src\\assistant\\server.py"]
    }
  }
}
```

If the file already has `mcpServers`, add only the `tradevex` part inside it.

## What Claude can read

| Tool | Gives |
|---|---|
| `app_health` | Age of each data source, where something needs attention, whether real trading is blocked |
| `research_summary` | Each study's verdict and pass mark, with plans and repeats counted apart |
| `study_trials` | Settings and test statistics of one study |
| `experiment_status` | What is left before the experiment can start, its rules and progress counts |
| `risk_and_paper_account` | Limits, how much is used, and account totals |
| `project_note` | Five short explanations written for Claude in `src/assistant/approved.py`. No project document is sent |

## What never passes

Everything Claude reads is sent to Anthropic, so nothing is copied from the app or from documents unless it was approved first:

- **Text:** every word Claude can receive is written in `src/assistant/approved.py`. The app's own text only selects one of those, and must match exactly.
- **Numbers:** each must be the expected kind and size. A price inside a correlation or a count is refused.
- **Dates:** read and written again, so nothing can follow them.
- **Anything else** becomes "withheld", and the answer names the field but not its content.

To share something new, a person adds it to `approved.py`. So a new study stays out until it has approved wording.

**One limit remains.** A wrong number of a believable size, in a field that holds such numbers, can't be recognised. That would need a fault in the app itself.

What stays out on purpose:

- **Market prices, and signals or indicators made from them.** NSE doesn't allow passing prices on. Upstox allows private analysis on your own computer, but on 28 December 2026 its team said the use of AI assistants would be [confirmed separately](https://community.upstox.com/t/historical-candle-v3-delisted-companies-no-trade-minutes-update-timing-and-private-use/19464).
- Experiment returns, companies waiting for review, and Claude's own saved scores.
- `.env`, tokens and broker details. The server doesn't read them.
- Share names and entry prices in the paper account.

`tests/test_assistant.py` puts invented prices and secrets inside each field of each page, one at a time, and checks that none reaches Claude. It also checks that every word sent is an approved one. This closes a leak found in review: a price written inside the permitted `note` field used to pass.

These limits cover this server only. Claude Code can also open project files, including the documents this server withholds. It can read and change files in a folder you open, if you let it: keep approving its actions yourself. Upstox has its own Claude plugins, and one of them (`upstox-skill`) can place orders. Don't install it for this project.

## Plan

| Step | State |
|---|---|
| 1. Read-only server with tests | Done. Only approved content since the privacy review |
| 2. You approve it in Claude Code and try it | Next |
| 3. Claude scores filings for the experiment, by file, as its rules already describe | After the experiment is registered |
| 4. Share prices with Claude | Only with written permission from Upstox |
| 5. Claude answers inside the TradeVex page | Not planned. It needs a paid API key |

Whether Claude's reading adds anything is measured by the experiment, not assumed.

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
| `app_health` | Age of each data source, warnings, whether real trading is blocked |
| `research_summary` | Each study's verdict and reason, with plans and repeats counted apart |
| `study_trials` | Settings and test statistics of one study |
| `experiment_status` | What is left before the experiment can start, its rules and progress counts |
| `risk_and_paper_account` | Limits, how much is used, and account totals |
| `project_note` | The reports in `docs/research` and `docs/terminal.md` |

## What never passes

Everything Claude reads is sent to Anthropic, so the server passes on only fields that are listed in its code. A new field in the app stays private until someone adds it there.

- **Market prices, and signals or indicators made from them.** NSE doesn't allow passing prices on. Upstox allows private analysis on your own computer, but on 28 December 2026 its team said the use of AI assistants would be [confirmed separately](https://community.upstox.com/t/historical-candle-v3-delisted-companies-no-trade-minutes-update-timing-and-private-use/19464).
- Experiment returns, companies waiting for review, and Claude's own saved scores.
- `.env`, tokens and broker details. The server doesn't read them.
- Share names and entry prices in the paper account.

`tests/test_assistant.py` adds invented prices and secrets to every answer of the app and checks that none reaches Claude.

These limits cover this server only. Claude Code can also read and change files in a folder you open, if you let it: keep approving its actions yourself. Upstox has its own Claude plugins, and one of them (`upstox-skill`) can place orders. Don't install it for this project.

## Plan

| Step | State |
|---|---|
| 1. Read-only server with tests | Done |
| 2. You approve it in Claude Code and try it | Next |
| 3. Claude scores filings for the experiment, by file, as its rules already describe | After the experiment is registered |
| 4. Share prices with Claude | Only with written permission from Upstox |
| 5. Claude answers inside the TradeVex page | Not planned. It needs a paid API key |

Whether Claude's reading adds anything is measured by the experiment, not assumed.

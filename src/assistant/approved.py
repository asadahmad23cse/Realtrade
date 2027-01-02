"""
Every word Claude can receive from TradeVex. Nothing is copied from the app's texts or from the project's documents.

To share something new, a person writes it here. Keep out prices, share names, returns of the experiment and private details.
"""

MASKED = "withheld"

VERDICTS = {
    "plan": "Plan: written before its test was opened. It isn't a result.",
    "failed": "Failed: it did not reach its pass mark.",
    "passed": "Passed its test. A person must still approve any use.",
    "pattern": "Pattern only: something stayed significant, but it isn't a trading rule.",
    "unfinished": "Not finished.",
    "unverified": "Can't be verified: the records disagree or are incomplete.",
    "unjudged": "No pass mark is written for it.",
}
STUDIES = {
    "signal_replay": ("Automatic signal rules on old prices", "A rule must beat the average share after costs with t above 3, before and after 2020. Even then only new signals can prove it."),
    "btc_single_input": ("Bitcoin inputs, one at a time", "Significant at 5% after counting every test. Costs aren't included."),
    "btc_walk_forward": ("Bitcoin models, walk-forward", "The strongest run's t after costs must be high enough for the number of runs tried."),
    "india_selection": ("Indian share selection rules", "A planned rule must beat both benchmarks after costs in 2020-2026, with t above 2 against all shares."),
    "india_selection_plan": ("Plan for the share selection test", "None. This is the plan itself."),
    "model_scope": ("One model per share or one shared model", "t above 2 in the final years."),
    "console_signal": ("Quant terminal signal, all shares", "BUY must beat the other shares over five sessions by more than the 0.52% cost of buying and selling, with t above 3.5."),
}
TRIAL_NOTES = {"", "plan", "final", "development", "development 2016-2019", "final 2020-2026", "BUY signals, 5 sessions",
               "written after 2013-2019 was seen and before 2020-2026 was opened"}
RULES = {"hybrid_best10", "broad_equal_weight", "momentum_10", "momentum_5", "fixed_watchlist_best5", "momentum_20", "reversal_30", "momentum_lowvol_10",
         "hybrid_30", "near_high_30", "momentum_lowvol_30", "fixed_watchlist_15", "momentum_30", "low_volatility_30", "factor model, daily",
         "breakout", "pullback", "momentum"}
INPUTS = {"ret_4h", "ret_24h", "ret_7d", "etf_5d_z", "fear_greed", "fear_greed_z", "funding", "funding_z", "trend", "volume_z", "oi_4h", "oi_24h", "vol_24h"}
MODELS = {"trees: price only", "trees: extras only", "trees: price + extras", "linear: price only", "linear: extras only", "linear: price + extras",
          "momentum_only", "shared_trees", "shared_linear", "sector_model", "own_model", "shared_plus_own"}
SAMPLES = {"since ETFs began", "since 2020, no ETF data"}
HORIZONS = {"4h", "24h"}

PHASES = {"pre-open", "open", "auction", "post-close", "closed"}
SOURCES = {
    "nse": ("NSE daily files", "Scanner, daily charts and market breadth. Automatic updates are off until NSE gives written permission."),
    "yahoo": ("Yahoo Finance", "Indices, intraday charts and company profiles. Unofficial, and never used by the experiment."),
    "upstox": ("Upstox", "The experiment's prices and corporate actions. Needs the owner's read-only token. It can't place orders."),
    "results": ("Results announcements", "Exact publication times for the experiment. Needs an allowed source."),
    "claude": ("Claude", "This optional read-only link. The app can't see whether it is in use."),
}
SOURCE_STATES = {"off", "loading", "unavailable", "stale", "eod", "delayed", "checked"}
ALERT_LEVELS = {"warning", "critical"}
ALERT_PAGES = {"signals", "system", "experiment", "risk", "portfolio"}

EXPERIMENT = {"not registered": "Nothing is being recorded yet.", "running": "Paper only. Results stay hidden until a decision point.",
              "ended": "The final decision is recorded and can't change.", "problem": "The journal has a problem. Open the experiment page in TradeVex."}
DECISIONS = {"insufficient evidence", "no events", "stop: no effect", "continue", "pass to extended paper trading", "fail: abandon", "inconclusive: stop",
             "inconclusive: continue unchanged", "insufficient evidence after the maximum number of seasons: stop"}
SEASON_STATES = {"open", "counted", "not counted"}
# What the app calls the item (a pattern, because one holds the year), and what Claude is told.
READINESS = (
    (r"Simulation matches the current code", "The simulated odds belong to the current rules"),
    (r"NSE holidays for 20\d\d are loaded", "This year's NSE holidays are loaded"),
    (r"Upstox check", "The Upstox check has been run and passed"),
    (r"Allowed source of exact results times", "An allowed source of exact results times, for at least 400 companies a season"),
    (r"Independent review of the rules", "Independent review of the rules, which can't change after registration"),
    (r"Someone runs the daily command from 08:00 to 09:10 on trading days", "Someone runs the daily command from 08:00 to 09:10 on trading days"),
    (r"Registered", "Registered. This is the last step"),
)
READINESS_STATES = {"done": "done", "todo": "to do", "problem": "problem", "you": "only a person can confirm"}
POWER_CASES = {
    "no edge before costs", "no edge after costs", "no edge after costs, strong stocks independent", "no edge after costs, strong stocks move together a lot",
    "no edge after costs, edge varies 2% by season", "no edge after costs, fat tails", "+8% in the first season only", "+1%", "+2%", "+3%", "+4%",
    "+2%, strong stocks independent", "+2%, edge varies 2% by season", "+3%, only 9% of reactions strong", "+3%, only 6% of reactions strong"}

LIMITS = {"Loss today": "At this loss, no new position opens that day.", "Open or ordered": "More positions are refused.",
          "Largest position": "No single share can take more of the account.", "Total in Indian shares": "The rest stays in cash.",
          "Likely bad day (1 in 20)": "The loss these holdings would have passed on 1 day in 20 over the last year.",
          "Average of those bad days": "How deep the worst 5% of days went on average."}
LIMIT_STATES = {"unknown", "breached", "near", "ok"}
UNITS = {"%", ""}

NOTES = {
    "about": (
        "TradeVex is a private research and paper-trading app for Indian shares, used by one person. Real orders are blocked in code. "
        "It shows end-of-day data and research records. No trading rule may be used until it passes a test whose pass mark was set beforehand "
        "and a person approves it."),
    "experiment_rules": (
        "Question: do shares that react strongly to quarterly results earn more over the next 20 sessions, after costs, than other companies reporting in the same season? "
        "The 500 most traded shares are fixed before each season. The reaction is the first full session after publication, compared with the group. "
        "Strong means at least 4% in the first season, then the previous season's top fifth. A paper trade buys at the next open and sells at the open 20 sessions later. "
        "Costs include real charges and 0.15% slippage each way. Results stay hidden until a decision point after four or eight seasons. "
        "Rules can't change after registration. It can't place orders."),
    "before_registration": (
        "Still needed: the Upstox check run by the owner on trading mornings; proof of whether Upstox takes dividends out of older prices, because the experiment adds "
        "dividends itself and would count them twice; an allowed source of the exchange's own publication times; and an independent review of the rules."),
    "research_method": (
        "Every trial is logged, including failures and repeats. Verdicts are calculated from the log. A pass mark chosen after a result was seen can reject a study, "
        "but never approve it. Shares that later stopped trading stay in the Indian share tests. Past results don't show what will happen next."),
    "what_is_withheld": (
        "Market prices, charts, signals and indicators; share names in the account; experiment returns; companies waiting for review; free text from the app; "
        "project documents; passwords, tokens and broker details."),
}

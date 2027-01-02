"""
Claude as a second pair of eyes on a signal: it reads public news and filings that the rules can't see.

- An assessment is saved before the share is bought and never changed, so it can be scored later. It changes no
  decision: not the signal, not the size, not a limit.
- Claude gets the share's symbol, the rule's wording and the dates. Never prices, the evidence figures or the account.
- Two ways: copy the question into Claude and paste its answer back, or a direct call, which costs money and is off
  until `claude.automatic` is set in config.yaml.
"""

from __future__ import annotations

import importlib.util
import json
import re
from datetime import date, datetime
from urllib.parse import urlparse

from src.desk import rules

MODEL = "claude-opus-5-6"
STANCES = ("supports", "neutral", "concerns")
MOST_SIGNALS, MOST_POINTS = 12, 6
TEXT = {"type": "string"}
POINT = {"type": "object", "additionalProperties": False, "required": ["text", "source", "published"], "properties": {"text": TEXT, "source": TEXT, "published": TEXT}}
ANSWER = {"type": "object", "additionalProperties": False, "required": ["assessments"], "properties": {"assessments": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["symbol", "stance", "summary", "points", "unknown"],
    "properties": {"symbol": TEXT, "stance": {"type": "string", "enum": list(STANCES)}, "summary": TEXT, "points": {"type": "array", "items": POINT}, "unknown": TEXT}}}}}
BRIEF = {"type": "object", "additionalProperties": False, "required": ["headline", "points", "watch"], "properties": {
    "headline": TEXT, "points": {"type": "array", "items": POINT}, "watch": TEXT}}


class Unusable(ValueError):
    """Claude's answer, or the connection to it, can't be used. The text explains why."""


def question(signals: list[dict], names: dict[str, str]) -> str:
    """One question for a day's signals, with public facts only."""
    lines = [f"- {s['symbol']}{' (' + names[s['symbol']] + ')' if names.get(s['symbol']) else ''}: {rules.STRATEGIES[s['strategy']].name if s['strategy'] in rules.STRATEGIES else 'my own idea'}" for s in signals]
    used = [r for r in rules.STRATEGIES.values() if any(s["strategy"] == r.id for s in signals)]
    return "\n".join([
        f"These NSE-listed shares gave an automatic paper-trading signal after the close on {max(s['day'] for s in signals)}. The rules only see prices, so check what they can't see.",
        "", *lines, "", *(f"{r.name}: {r.idea} Weakness: {r.weakness}" for r in used), "",
        "For each share, search recent public news and exchange filings: results dates, results, orders, pledges, governance, legal cases, dilution, takeovers and sector news.",
        f"Then give a stance on holding it for the next few weeks: {', '.join(STANCES)}. Use neutral when you find nothing that matters.",
        "Each point needs the exact https address of its source and the publication date. Leave a point out if you can't give both. Never guess a price, a probability or a date. "
        "Put what you couldn't find out in `unknown`. This is for a paper-trading record, not advice.",
        "", "Answer with only this JSON:",
        '{"assessments": [{"symbol": "...", "stance": "supports | neutral | concerns", "summary": "one or two sentences", "points": [{"text": "...", "source": "https://...", "published": "YYYY-MM-DD"}], "unknown": "..."}]}'])


def brief_question(day: date) -> str:
    return "\n".join([
        f"Write a short briefing for someone who follows NSE-listed shares, for the session of {day:%d %B %Y}.",
        "Search today's public news: global markets overnight, RBI and government news, large company announcements, and events due that day.",
        f"Give at most {MOST_POINTS} points that matter most. Each needs the exact https address of its source and the publication date. Leave a point out if you can't give both.",
        "Don't predict the market, recommend shares or quote index levels.",
        "", "Answer with only this JSON:", '{"headline": "one sentence", "points": [{"text": "...", "source": "https://...", "published": "YYYY-MM-DD"}], "watch": "what is due or uncertain"}'])


def _json(text: str) -> dict:
    """The JSON in an answer, also when Claude put words or a code fence around it."""
    found = re.search(r"\{.*\}", text, re.S)
    try:
        answer = json.loads(found.group(0)) if found else None
    except json.JSONDecodeError:
        answer = None
    if not isinstance(answer, dict):
        raise Unusable("No readable JSON in this answer. Copy Claude's whole answer.")
    return answer


def _words(value, most: int) -> str:
    return " ".join(value.split())[:most] if isinstance(value, str) else ""


def _points(found, today: date) -> tuple[list[dict], int]:
    """Points with a real source address and a date that isn't in the future. Returns also how many were dropped."""
    kept, seen = [], found if isinstance(found, list) else []
    for point in seen:
        if not isinstance(point, dict):
            continue
        address = urlparse(str(point.get("source", "")).strip())
        try:
            published = date.fromisoformat(str(point.get("published", ""))[:10])
        except ValueError:
            continue
        if address.scheme == "https" and "." in (address.hostname or "") and published <= today and _words(point.get("text"), 400):
            kept.append({"text": _words(point["text"], 400), "source": address.geturl()[:500], "site": address.hostname.removeprefix("www."), "published": published.isoformat()})
    return kept[:MOST_POINTS], len(seen) - len(kept)


def read_answer(text: str, signals: list[dict], today: date) -> list[dict]:
    """Checked assessments for these signals. A stance other than neutral needs at least one sourced point."""
    answer = _json(text)
    listed = answer.get("assessments") if isinstance(answer.get("assessments"), list) else [answer]
    by_symbol = {s["symbol"]: [x for x in signals if x["symbol"] == s["symbol"]] for s in signals}
    out = []
    for row in listed:
        if not isinstance(row, dict) or str(row.get("symbol", "")).strip().upper() not in by_symbol:
            continue
        stance, summary = str(row.get("stance", "")).strip().lower(), _words(row.get("summary"), 600)
        if stance not in STANCES or not summary:
            raise Unusable(f"{row['symbol']}: needs a summary and one of {', '.join(STANCES)}")
        points, dropped = _points(row.get("points"), today)
        if stance != "neutral" and not points:
            raise Unusable(f"{row['symbol']}: '{stance}' needs at least one point with an https source and its date")
        for signal in by_symbol.pop(str(row["symbol"]).strip().upper()):
            out.append({"signal": signal["id"], "symbol": signal["symbol"], "stance": stance, "summary": summary, "points": points, "dropped": dropped, "unknown": _words(row.get("unknown"), 400)})
        by_symbol.setdefault(str(row["symbol"]).strip().upper(), [])
    if not out:
        raise Unusable("This answer names none of the shares that are waiting")
    return out


def read_brief(text: str, today: date) -> dict:
    answer = _json(text)
    points, dropped = _points(answer.get("points"), today)
    headline = _words(answer.get("headline"), 240)
    if not headline or not points:
        raise Unusable("A briefing needs a headline and at least one point with an https source and its date")
    return {"headline": headline, "points": points, "dropped": dropped, "watch": _words(answer.get("watch"), 400)}


def state(config: dict) -> dict:
    """Whether the direct call may run. The app never claims a connection it hasn't tried."""
    on = bool(config.get("automatic"))
    installed = importlib.util.find_spec("anthropic") is not None
    text = "Off. Copy the question to Claude and paste the answer back." if not on else "On, but the anthropic package isn't installed" if not installed else "On. Each question costs money."
    return {"automatic": on, "ready": on and installed, "installed": installed, "daily": int(config.get("daily_calls", 2)), "model": MODEL, "text": text}


def ask(prompt: str, schema: dict, searches: int = 12) -> tuple[str, str]:
    """One paid call with web search. Returns the JSON text and the model that answered."""
    import anthropic  # optional: only needed once a person has turned the direct call on

    request = {"model": MODEL, "max_tokens": 16000, "betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default",
               "tools": [{"type": "web_search_20260318", "name": "web_search", "max_uses": searches}],
               "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": schema}}}
    messages: list[dict] = [{"role": "user", "content": prompt}]
    try:
        client = anthropic.Anthropic(timeout=600.0, max_retries=2)
        answer = client.beta.messages.create(messages=messages, **request)
        for _ in range(5):
            if answer.stop_reason != "pause_turn":
                break
            messages.append({"role": "assistant", "content": answer.content})
            if getattr(answer, "container", None):
                request["container"] = answer.container.id
            answer = client.beta.messages.create(messages=messages, **request)
    except anthropic.AuthenticationError:
        raise Unusable("Claude refused the sign-in") from None
    except anthropic.RateLimitError:
        raise Unusable("Claude's usage limit was reached. Try later.") from None
    except anthropic.APIStatusError as error:
        raise Unusable(f"Claude answered with error {error.status_code}") from None
    except anthropic.APIConnectionError:
        raise Unusable("Claude couldn't be reached") from None
    except anthropic.AnthropicError as error:
        raise Unusable(f"Claude isn't set up ({type(error).__name__})") from None
    if answer.stop_reason != "end_turn":
        raise Unusable(f"Claude gave no complete answer ({answer.stop_reason})")
    text = next((b.text for b in reversed(answer.content) if b.type == "text"), "")
    return text, answer.model


def score(rows: list[dict]) -> list[dict]:
    """How confirmed signals did by Claude's stance before they were bought. Shown as counts until enough have a fair comparison."""
    from src.desk import measure
    out = []
    for stance in STANCES:
        mine = [r for r in rows if r.get("assessment") and r["assessment"]["stance"] == stance]
        found = measure.summarise(mine)
        out.append({"stance": stance, "count": found["count"], "enough": bool(found.get("compared_enough")), "ahead": found.get("ahead") if found.get("compared_enough") else None, "rate": found.get("rate") if found["enough"] else None})
    return out


def stamp(now: datetime) -> str:
    return f"{now:%Y-%m-%dT%H:%M:%S}"

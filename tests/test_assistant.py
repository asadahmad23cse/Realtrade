"""What Claude can read: only approved words and checked numbers, never prices, hidden results, secrets or a way to act."""

import asyncio
import copy
import io
import json
import re
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from mcp import Client

from src.assistant import approved, server
from src.dashboard import api
from src.dashboard.terminal import routes
from tests.test_terminal import TerminalCase

ROOT = Path(server.__file__).resolve().parents[2]
CANARY = 98765.4321
TOOLS = {"app_health": {}, "research_summary": {}, "study_trials": {"study_id": "india_selection"}, "experiment_status": {}, "risk_and_paper_account": {}, "project_note": {}}


def poison(value):
    """Add a secret price to every object, as if the app had grown new fields."""
    if isinstance(value, dict):
        return {**{k: poison(v) for k, v in value.items()}, "close": CANARY, "result": {"advantage": CANARY}, "entry_price": CANARY, "token": "SECRET-TOKEN", "symbol": "SECRET-TOKEN"}
    return [poison(v) for v in value] + ([{"price": CANARY}] if value and isinstance(value[0], dict) else []) if isinstance(value, list) else value


SECRET = "RELIANCE last traded at 2,470.55, token eyJhbGciOi.SECRET"
TOOL_PAGES = {"app_health": ["status"], "research_summary": ["research"], "study_trials": ["research"], "experiment_status": ["experiment"],
              "risk_and_paper_account": ["risk", "portfolio"]}
# What the experiment page holds once it is running. The real page is empty until registration.
RUNNING = {"state": "running", "message": "Paper only.", "registered_at": "2027-02-01T09:00:00+05:30", "next_decision": {"after": 4, "counted": 1}, "result": {"advantage": CANARY},
           "decisions": [{"checkpoint": "2", "decision": "continue", "recorded_at": "2027-08-01T09:00:00+05:30"}], "amendments": [SECRET],
           "seasons": [{"season": "2026-12-31", "companies": 500, "recorded": 420, "needed": 400, "waiting": 3, "late": 1, "no_data": 2, "state": "open",
                        "needs_review": ["2026-12-31|SECRETCO"], "reasons": [SECRET]}]}


def leaves(value, path=()):
    """One path to every kind of field: only the first two items of a list are visited."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from leaves(inner, (*path, key))
    elif isinstance(value, list):
        for n, inner in enumerate(value[:2]):
            yield from leaves(inner, (*path, n))
    else:
        yield path


def replaced(page, path, new):
    page = copy.deepcopy(page)
    inner = page
    for step in path[:-1]:
        inner = inner[step]
    inner[path[-1]] = new(inner[path[-1]])
    return page


def words(value):
    if isinstance(value, dict):
        for inner in value.values():
            yield from words(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from words(inner)
    elif isinstance(value, str):
        yield value


def approved_words() -> set[str]:
    def every(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for key, inner in value.items():
                yield key
                yield from every(inner)
        elif isinstance(value, (set, tuple, list)):
            for inner in value:
                yield from every(inner)
    return {w for name, value in vars(approved).items() if name.isupper() for w in every(value)} | {"paper"} | {str(n) for n in range(1, 21)}


async def ask(calls: list[tuple[str, dict]]):
    async with Client(server.server) as client:
        return (await client.list_tools()).tools, [await client.call_tool(name, arguments) for name, arguments in calls]


class AssistantTests(TerminalCase):
    def setUp(self) -> None:
        super().setUp()
        swap = patch.object(routes, "terminal", self.terminal)
        swap.start()
        self.addCleanup(swap.stop)
        self.web = TestClient(api.app)

    def app(self, page: str) -> dict:
        self.assertIn(page, server.PAGES)
        return self.web.get(f"/api/terminal/{page}").json()

    def call(self, *calls, read=None):
        with patch.object(server, "read", read or self.app):
            return asyncio.run(ask(list(calls)))

    def test_only_these_read_only_tools_exist(self) -> None:
        tools, _ = self.call()
        self.assertEqual({t.name for t in tools}, set(TOOLS))
        for tool in tools:
            self.assertTrue(tool.annotations.read_only_hint, tool.name)
            self.assertFalse(tool.annotations.destructive_hint, tool.name)

    def test_every_tool_answers_from_the_real_pages(self) -> None:
        _, answers = self.call(*TOOLS.items())
        found = {name: json.loads(a.content[0].text) for name, a in zip(TOOLS, answers)}
        self.assertFalse(found["app_health"]["live_trading"])
        self.assertEqual((found["research_summary"]["trials"], found["research_summary"]["plans"]), (90, 1))
        self.assertEqual(found["study_trials"]["rows"][0]["params"]["rule"], "broad_equal_weight")
        self.assertEqual(found["experiment_status"]["state"], "not registered")
        self.assertEqual({name: a.get("withheld_fields", []) for name, a in found.items()}, {name: [] for name in TOOLS})
        self.assertEqual(found["research_summary"]["studies_without_approved_wording"], 0)
        self.assertEqual(len(found["risk_and_paper_account"]["risk"]["limits"]), 5)

    def test_unlisted_fields_never_leave(self) -> None:
        _, answers = self.call(*TOOLS.items(), read=lambda page: poison(self.app(page)))
        for name, answer in zip(TOOLS, answers):
            self.assertFalse(answer.is_error, name)
            text = answer.model_dump_json()
            for secret in ("98765", "SECRET-TOKEN", "advantage", "entry_price"):
                self.assertNotIn(secret, text, name)

    def pages(self) -> dict:
        return {**{page: self.app(page) for page in server.PAGES}, "running": {**self.app("experiment"), **RUNNING}}

    def test_no_field_can_carry_text_from_the_app(self) -> None:
        """Every field of every page, one at a time: a secret in place of its value, after it, or in a number's place."""
        pages, tried = self.pages(), 0
        for tool, names in {**TOOL_PAGES, "running": ["running"]}.items():
            call = getattr(server, "experiment_status" if tool == "running" else tool)
            for name in names:
                for path in leaves(pages[name]):
                    for new in (lambda old: SECRET, lambda old: f"{old} {SECRET}", lambda old: f"{old}\n{CANARY}", lambda old: CANARY + 1e9, lambda old: [SECRET], lambda old: {"text": SECRET}):
                        changed = replaced(pages[name], path, new)
                        with patch.object(server, "read", lambda page: changed if page == name or name == "running" else pages[page]):
                            arguments = TOOLS["study_trials"] if tool == "study_trials" else {}
                            try:
                                text = json.dumps(call(**arguments))
                            except server.Unavailable as problem:
                                text = str(problem)
                        tried += 1
                        for part in ("2,470", "RELIANCE", "eyJ", "SECRET", "98765", "1000098765"):
                            self.assertNotIn(part, text, (tool, path))
        self.assertGreater(tried, 1000)

    def test_a_price_inside_an_approved_field_is_withheld_and_named(self) -> None:
        """The case found in review: an invented price inside the permitted `note` field."""
        page = self.app("research")
        for family in page["families"]:
            for row in family["rows"]:
                row["note"] = f"final, close {CANARY}"
        _, (reply,) = self.call(("study_trials", TOOLS["study_trials"]), read=lambda _: page)
        found = json.loads(reply.content[0].text)
        self.assertNotIn("98765", reply.model_dump_json())
        self.assertEqual(found["withheld_fields"], ["note"])
        self.assertEqual({row["note"] for row in found["rows"]}, {"withheld"})

    def test_every_word_sent_is_approved(self) -> None:
        pages = self.pages()
        for running in (False, True):
            read = lambda page: pages["running"] if running and page == "experiment" else pages[page]
            calls = [*[(n, a) for n, a in TOOLS.items() if n != "study_trials"], *[("study_trials", {"study_id": s}) for s in approved.STUDIES]]
            _, answers = self.call(*calls, read=read)
            for (name, _), reply in zip(calls, answers):
                for text in words(json.loads(reply.content[0].text)):
                    if not re.fullmatch(r"\d{4}-\d\d-\d\d(T\d\d:\d\d\+\d\d:\d\d)?", text, re.ASCII):
                        self.assertIn(text, approved_words(), name)

    def test_approved_words_hold_nothing_private(self) -> None:
        for text in approved_words():
            self.assertNotRegex(text, r"₹|\bRs\.?\s*\d|\bINR\b|\bIN[EF][0-9A-Z]{9}\b|eyJ|@|https?:|[A-Za-z]:\\\\|\.env|[A-Za-z0-9_-]{32,}")

    def test_wrong_kinds_of_numbers_are_refused(self) -> None:
        for check, value in ((server.ratio, 1.2), (server.ratio, True), (server.ratio, "0.5"), (server.ratio, float("nan")), (server.change, 2470.55), (server.sharpe, 2470.55),
                             (server.count, 2470.55), (server.count, -1), (server.flag, 1), (server.when, "2026-12-31 close 2470"), (server.when, 2470)):
            self.assertRaises(server.Refused, check, value)

    def test_unexpected_answers_never_show_their_content(self) -> None:
        for page in ({}, {"families": SECRET, "seasons": SECRET, "sources": SECRET, "limits": SECRET}, {"families": [SECRET, {"id": SECRET, "title": SECRET}, {"id": [SECRET]}]}):
            _, answers = self.call(*TOOLS.items(), read=lambda _: page)
            for reply in answers:
                self.assertNotIn("SECRET", reply.model_dump_json())
                self.assertNotIn("2,470", reply.model_dump_json())
        def broken(_):
            raise ValueError(SECRET)
        _, answers = self.call(("app_health", {}), read=broken)
        self.assertTrue(answers[0].is_error)
        self.assertNotIn("SECRET", answers[0].model_dump_json())

    def test_project_documents_are_never_sent(self) -> None:
        documents = list((ROOT / "docs").rglob("*.md"))
        self.assertTrue(documents)
        for path in documents:
            _, (reply,) = self.call(("project_note", {"name": path.stem}))
            self.assertTrue(reply.is_error, path.stem)
        with patch("builtins.open", side_effect=AssertionError("a file was opened")), patch.object(Path, "read_text", side_effect=AssertionError("a file was read")):
            for name in approved.NOTES:
                self.assertEqual(server.project_note(name), {"name": name, "text": approved.NOTES[name]})

    def test_the_quoted_cost_is_the_recorded_one(self) -> None:
        saved = json.loads((ROOT / "research_log/console_signal.json").read_text(encoding="utf-8"))
        self.assertIn(f"{saved['round_trip_cost']:.2%}", approved.STUDIES["console_signal"][1])

    def test_pages_with_prices_or_actions_are_out_of_reach(self) -> None:
        for page in ("candles", "quant", "signals", "indicators", "scanner", "overview", "company", "indices", "journal", "plan", "../../auth/token", "status?x=1", "//evil.test"):
            with self.assertRaises(server.Unavailable):
                server.read(page)

    def test_requests_stay_on_this_computer_and_only_read(self) -> None:
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = b"{}"
        with patch.object(server.urllib.request, "build_opener", return_value=opener) as build:
            for page in server.PAGES:
                server.read(page)
        for call in opener.open.call_args_list:
            request = call.args[0]
            self.assertEqual((request.get_method(), request.host, request.data), ("GET", "127.0.0.1:8000", None))
        proxy, redirect = build.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirect.redirect_request(None, None, 302, "", {}, "http://evil.test"))

    def test_problems_are_explained(self) -> None:
        def failing(error):
            opener = MagicMock()
            opener.open.side_effect = error
            return patch.object(server.urllib.request, "build_opener", return_value=opener)
        with failing(urllib.error.URLError("refused")), self.assertRaisesRegex(server.Unavailable, "isn't running"):
            server.read("status")
        with failing(urllib.error.HTTPError("", 404, "", {}, io.BytesIO())), self.assertRaisesRegex(server.Unavailable, "another app"):
            server.read("status")
        _, (study, note) = self.call(("study_trials", {"study_id": "x"}), ("project_note", {"name": "../../.env"}))
        self.assertTrue(study.is_error and note.is_error)
        self.assertIn("Choose one of", study.content[0].text)
        self.assertIn("Choose one of", note.content[0].text)

    def test_long_studies_come_in_parts(self) -> None:
        with patch.object(server, "MAX_ROWS", 10):
            _, parts = self.call(*[("study_trials", {"study_id": "india_selection", "start": n}) for n in (0, 10, 20)])
        rows = [json.loads(p.content[0].text)["rows"] for p in parts]
        self.assertEqual([len(r) for r in rows], [10, 10, 7])

    def test_project_setting_starts_this_server(self) -> None:
        entry = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["tradevex"]
        self.assertEqual(entry, {"command": ".venv/Scripts/python.exe", "args": ["src/assistant/server.py"]})
        self.assertEqual(Path(server.__file__).resolve(), (ROOT / entry["args"][0]).resolve())


if __name__ == "__main__":
    unittest.main()

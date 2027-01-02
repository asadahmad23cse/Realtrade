"""What Claude can read: only listed fields, never prices, hidden results, secrets or a way to act."""

import asyncio
import io
import json
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from mcp import Client

from src.assistant import server
from src.dashboard import api
from src.dashboard.terminal import routes
from tests.test_terminal import TerminalCase

CANARY = 98765.4321
TOOLS = {"app_health": {}, "research_summary": {}, "study_trials": {"study": "india_selection"}, "experiment_status": {}, "risk_and_paper_account": {}, "project_note": {}}


def poison(value):
    """Add a secret price to every object, as if the app had grown new fields."""
    if isinstance(value, dict):
        return {**{k: poison(v) for k, v in value.items()}, "close": CANARY, "result": {"advantage": CANARY}, "entry_price": CANARY, "token": "SECRET-TOKEN", "symbol": "SECRET-TOKEN"}
    return [poison(v) for v in value] + ([{"price": CANARY}] if value and isinstance(value[0], dict) else []) if isinstance(value, list) else value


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
        self.assertEqual(len(found["risk_and_paper_account"]["risk"]["limits"]), 5)

    def test_unlisted_fields_never_leave(self) -> None:
        _, answers = self.call(*TOOLS.items(), read=lambda page: poison(self.app(page)))
        for name, answer in zip(TOOLS, answers):
            self.assertFalse(answer.is_error, name)
            text = answer.model_dump_json()
            for secret in ("98765", "SECRET-TOKEN", "advantage", "entry_price"):
                self.assertNotIn(secret, text, name)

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
        _, (study, note) = self.call(("study_trials", {"study": "x"}), ("project_note", {"name": "../../.env"}))
        self.assertTrue(study.is_error and note.is_error)
        self.assertIn("Choose one of", study.content[0].text)
        self.assertIn("Choose one of", note.content[0].text)

    def test_long_studies_come_in_parts(self) -> None:
        with patch.object(server, "MAX_ROWS", 10):
            _, parts = self.call(*[("study_trials", {"study": "india_selection", "start": n}) for n in (0, 10, 20)])
        rows = [json.loads(p.content[0].text)["rows"] for p in parts]
        self.assertEqual([len(r) for r in rows], [10, 10, 7])

    def test_project_setting_starts_this_server(self) -> None:
        entry = json.loads((server.ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["tradevex"]
        self.assertEqual(entry, {"command": ".venv/Scripts/python.exe", "args": ["src/assistant/server.py"]})
        self.assertEqual(Path(server.__file__).resolve(), (server.ROOT / entry["args"][0]).resolve())


if __name__ == "__main__":
    unittest.main()

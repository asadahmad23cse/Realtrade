"""The results experiment's page: correct, blind before decisions, and unable to write."""

import json
import sqlite3
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.dashboard import api, experiment_status
from src.dashboard.experiment_status import ReadOnlyJournal, status
from src.experiment.results_drift import DESIGN
from tests.test_results_drift import StoppingTests, app, drift, ist

NOW = ist("2027-06-20T09:00")


class PageTests(StoppingTests):
    """Uses the prepared seasons of StoppingTests, without repeating its tests."""

    def show(self, now=NOW) -> dict:
        return status(self.journal.path, self.folder / "heads.txt", now)

    def test_missing_journal_is_not_created(self) -> None:
        path = self.folder / "sub" / "none.db"
        self.assertEqual(status(path, self.folder / "h", NOW)["state"], "not registered")
        self.assertFalse(path.parent.exists())

    def test_looking_never_writes_even_when_a_decision_is_due(self) -> None:
        for period in self.periods[:2]:
            self.add_season(period, -0.03)
        before = self.journal.verify()
        out = self.show()
        self.assertEqual(self.journal.verify(), before)
        self.assertEqual((out["state"], out["decisions"], out["next_decision"]), ("running", [], {"after": 2, "counted": 0}))
        with self.assertRaises(sqlite3.OperationalError):
            ReadOnlyJournal(self.journal.path).add("event", "x", {}, NOW)

    def test_figures_appear_only_after_the_four_season_decision(self) -> None:
        for period in self.periods[:2]:
            self.add_season(period, 0.05)
        app.report(self.journal, NOW)
        early = self.show()
        self.assertEqual((early["decisions"][0]["decision"], early["result"], early["next_decision"]), ("continue", None, {"after": 4, "counted": 2}))
        self.assertNotIn("advantage", json.dumps(early))
        for period in self.periods[2:]:
            self.add_season(period, 0.05)
        app.report(self.journal, self.later)
        late = self.show(self.later)
        self.assertEqual((late["state"], late["next_decision"]), ("ended", None))
        self.assertAlmostEqual(late["result"]["advantage"], self.journal.read("verdict")["4"]["primary"]["advantage"])

    def test_counts_match_the_report(self) -> None:
        self.add_season(self.periods[0], 0.0)
        report = app.report(self.journal, NOW)["seasons"][self.periods[0]]
        row = self.show()["seasons"][0]
        self.assertEqual((row["recorded"], row["strong"], row["late"], row["waiting"], row["needs_review"]),
                         (report["events"], report["strong"], report["late"], report["waiting"], report["needs_review"]))
        self.assertEqual((row["state"], row["needed"]), ("counted", 16))

    def test_changed_code_and_altered_journal_are_shown_as_problems(self) -> None:
        with patch.object(app, "code_fingerprint", return_value={}):
            self.assertEqual(self.show()["state"], "problem")
        with closing(sqlite3.connect(self.journal.path, isolation_level=None)) as db:
            db.execute("DROP TRIGGER no_update")
            db.execute("UPDATE journal SET payload = '{}'")
        self.assertEqual(self.show()["state"], "problem")

    def test_upstox_summary_is_reflected(self) -> None:
        path = self.folder / "check.json"
        for found, expected in (("pass", "done"), ("review", "you"), ("fail", "problem")):
            path.write_text(json.dumps({"checked_at": "2027-01-04T08:10:00", "results": {"a": {"status": found}}}))
            with patch.object(experiment_status, "UPSTOX_CHECK", path):
                self.assertEqual({r["item"]: r["status"] for r in self.show()["readiness"]}["Upstox check"], expected)

    def test_page_and_menu(self) -> None:
        self.assertIn("/api/experiment", api.experiment_page())
        self.assertNotIn("innerHTML", api.experiment_page())
        for page in Path(api.STATIC_DIR).glob("*.html"):
            self.assertIn('href="/experiment"', page.read_text(encoding="utf-8"), page.name)
        # The published schema and real answers, because the objects in app.routes differ between FastAPI versions.
        routes = {path: set(found) for path, found in api.app.openapi()["paths"].items() if "experiment" in path}
        self.assertEqual(routes, {"/experiment": {"get"}, "/api/experiment": {"get"}, "/api/terminal/experiment": {"get"}})
        client = TestClient(api.app)
        for path in routes:
            self.assertEqual([client.request(way, path).status_code for way in ("POST", "PUT", "PATCH", "DELETE")], [405] * 4, path)


for name in [n for n in dir(StoppingTests) if n.startswith("test_")]:
    setattr(PageTests, name, None)  # already run in their own file
del StoppingTests

if __name__ == "__main__":
    unittest.main()

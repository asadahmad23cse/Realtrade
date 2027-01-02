"""Research verdicts come from the recorded numbers: change the numbers and the verdict must change."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.research import experiment_log, verdicts

ROWS = experiment_log.read()


def family(rows: list[dict], name: str) -> dict:
    return next(f for f in verdicts.summary(rows)["families"] if f["id"] == name)


def edited(name: str, change) -> list[dict]:
    rows = copy.deepcopy(ROWS)
    for row in rows:
        if row["family"] == name:
            change(row)
    return rows


class VerdictTests(unittest.TestCase):
    def test_plans_and_repeats_are_not_trials(self) -> None:
        out = verdicts.summary(ROWS)
        self.assertEqual(out["records"], out["plans"] + out["trials"] + out["repeats"])
        self.assertEqual((out["plans"], out["trials"], out["repeats"], out["passed"]), (2, 93, 19, []))
        plan = family(ROWS, "india_selection_plan")
        self.assertEqual((plan["state"], plan["trials"]), ("plan", 0))

    def test_every_recorded_study_is_judged(self) -> None:
        states = {f["id"]: f["state"] for f in verdicts.summary(ROWS)["families"]}
        self.assertEqual(states, {"india_selection": "failed", "india_selection_plan": "plan", "model_scope": "failed", "console_signal": "failed", "signal_replay": "failed",
                                  "btc_single_input": "pattern", "btc_walk_forward": "failed"})

    def test_share_rules_pass_only_by_the_written_plan(self) -> None:
        def lift(rule):
            def change(row):
                if row["note"] == "final" and row["params"]["rule"] == rule:
                    row["metrics"] |= {"vs_broad": 0.05, "t_vs_broad": 2.5, "t_vs_fund": 2.0}
            return change
        self.assertEqual(family(edited("india_selection", lift("momentum_30")), "india_selection")["state"], "passed")
        self.assertEqual(family(edited("india_selection", lift("momentum_5")), "india_selection")["state"], "failed")  # not one of the planned rules
        late = edited("india_selection_plan", lambda row: row.update(at="2027-06-01T00:00:00+00:00"))
        self.assertEqual(family(late, "india_selection")["state"], "unverified")
        early = [r for r in ROWS if r["note"] != "final"]
        self.assertEqual(family(early, "india_selection")["state"], "unfinished")

    def test_a_pass_mark_chosen_afterwards_never_approves(self) -> None:
        for name, metric in (("model_scope", "t"), ("btc_walk_forward", "net_t")):
            out = verdicts.summary(edited(name, lambda row, m=metric: row["metrics"].update({m: 9.0})))
            self.assertEqual(next(f for f in out["families"] if f["id"] == name)["state"], "pattern")
            self.assertEqual(out["passed"], [])

    def test_bitcoin_inputs_follow_the_corrected_p(self) -> None:
        none = edited("btc_single_input", lambda row: row["metrics"].update(p_adjusted=0.04))  # 0.08 after counting both horizons
        self.assertEqual(family(none, "btc_single_input")["state"], "failed")

    def test_signal_verdict_needs_matching_records(self) -> None:
        saved = json.loads(verdicts.MARKET_TEST.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "signal.json"
            with patch.object(verdicts, "MARKET_TEST", path):
                self.assertEqual(family(ROWS, "console_signal")["state"], "unverified")  # missing file
                path.write_text(json.dumps({**saved, "passed": True}), encoding="utf-8")
                self.assertEqual(family(ROWS, "console_signal")["state"], "unverified")  # a typed-in pass
                good = {**saved, "passed": True, "BUY": {**saved["BUY"], "ahead": 0.01, "t": 4.0}}
                path.write_text(json.dumps(good), encoding="utf-8")
                self.assertEqual(family(ROWS, "console_signal")["state"], "unverified")  # the log says otherwise
                agreed = edited("console_signal", lambda row: row["metrics"].update(vs_broad=0.01, t_vs_broad=4.0))
                self.assertEqual(family(agreed, "console_signal")["state"], "passed")

    def test_altered_unknown_or_incomplete_records_get_no_verdict(self) -> None:
        self.assertEqual(family(edited("model_scope", lambda row: row["params"].update(horizon=5)), "model_scope")["state"], "unverified")
        self.assertEqual(family(edited("btc_walk_forward", lambda row: row["metrics"].pop("net_t")), "btc_walk_forward")["state"], "unverified")
        new = {"id": experiment_log.trial_id("new", {"a": 1}), "at": "2027-01-03", "family": "new", "params": {"a": 1}, "metrics": {"t": 9.0}, "note": ""}
        self.assertEqual(family([*ROWS, new], "new")["state"], "unjudged")


if __name__ == "__main__":
    unittest.main()

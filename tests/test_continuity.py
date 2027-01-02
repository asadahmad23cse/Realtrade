"""Exact risk limits, and no trade on a record that is missing, shortened, replaced or written by two programs."""

import contextlib
import io
import math
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from src.desk import recover
from src.desk.alone import release
from src.desk.continuity import back_up
from src.desk.desk import Refused
from src.desk.ledger import FOLDER, PATH, Ledger, folders
from src.desk.recover import Recovery
from src.desk.watch import Watch
from src.experiment.journal import Journal, JournalError
from src.risk.kelly import PortfolioRiskGuard
from tests.test_desk import LAST, LIMITS, DeskCase, at

ROOT = Path(__file__).resolve().parents[1]
WHY = "An invented accident for this test"


class BoundaryTests(unittest.TestCase):
    """At a loss limit buying stops. Every other limit may be used in full, but not passed."""

    FULL = {"max_daily_drawdown_pct": 5.0, "max_total_drawdown_pct": 10.0, "max_open_positions": 8, "max_indian_exposure_pct": 40.0, "var_limit_pct": 3.0, "cvar_limit_pct": 4.0, "correlation_threshold": 0.7}

    def ask(self, size=5.0, held=(), daily=0.0, limits=None, **more) -> bool:
        positions = [{"asset": f"H{n}", "asset_class": "indian_stock", "position_size_pct": x} for n, x in enumerate(held)]
        return PortfolioRiskGuard({**self.FULL, **(limits or {})}).check_all(SimpleNamespace(asset="N", asset_class="indian_stock", signal="BUY", position_size_pct=size), positions, daily, **more)[0]

    def test_an_exact_loss_limit_always_stops(self) -> None:
        self.assertFalse(self.ask(total_drawdown_pct=100 * (1 - 99_000 / 110_000)))  # the reviewed case
        for peak in range(100_000, 130_000, 10):
            total, daily = 100 * (1 - round(peak * 0.9, 2) / peak), 100 * (round(peak * 0.95, 2) / peak - 1)
            self.assertFalse(self.ask(total_drawdown_pct=total), peak)
            self.assertFalse(self.ask(daily=daily), peak)

    def test_one_paisa_before_a_loss_limit_still_trades(self) -> None:
        for peak in (100_000, 110_000, 1_234_567.89, 50_000_000):
            self.assertTrue(self.ask(total_drawdown_pct=100 * (1 - (peak * 0.9 + 0.01) / peak)), peak)
            self.assertTrue(self.ask(daily=100 * ((peak * 0.95 + 0.01) / peak - 1)), peak)

    def test_the_other_limits_may_be_used_in_full(self) -> None:
        self.assertTrue(self.ask(held=[5.0] * 7))
        self.assertTrue(self.ask(size=0.1, held=[0.1, 0.1], limits={"max_indian_exposure_pct": 0.3}))  # adds up to 0.30000000000000004
        self.assertFalse(self.ask(size=5.001, held=[5.0] * 7))
        self.assertFalse(self.ask(held=[1.0] * 8))
        for name, limit in (("portfolio_var_pct", 3.0), ("portfolio_cvar_pct", 4.0)):
            self.assertTrue(self.ask(**{name: limit + 1e-12}))
            self.assertFalse(self.ask(**{name: limit + 0.001}))

    def test_a_figure_that_is_no_number_refuses(self) -> None:
        for bad in (math.nan, math.inf, None):
            for name in ("portfolio_var_pct", "portfolio_cvar_pct", "total_drawdown_pct", "daily", "size"):
                self.assertFalse(self.ask(**{name: bad}), (name, bad))
            self.assertFalse(self.ask(held=[bad]), bad)
        for name in self.FULL:
            for bad in (math.nan, None, "ten"):
                self.assertFalse(self.ask(limits={name: bad}), (name, bad))


class RecordCase(DeskCase):
    def setUp(self) -> None:
        super().setUp()
        self.copies, self.told = self.path.parent / "copies", []
        self.desk.run()
        self.assertEqual(self.accepted(), 8)
        self.rows_before = Journal(self.path).verify()
        self.clock = at("2026-12-31T19:30")

    def accepted(self) -> int:
        return sum(s["decision"] == "accepted" for s in self.desk.ledger.read()["signal"].values())

    def work(self) -> Recovery:
        return Recovery(Ledger(self.path), [self.copies], self.clock)

    def files(self) -> dict:
        return {f.name: f.read_bytes() for f in self.copies.iterdir()}

    def blocked(self, *words: str) -> None:
        """A new app on this record buys and writes nothing, and says why at once."""
        record, kept = self.path.read_bytes() if self.path.exists() else None, self.files()
        self.desk = self.build()
        problem = self.desk.run()["problem"]
        for word in words:
            self.assertIn(word, problem)
        for action in (lambda: self.desk.open_trade("S5", None, None, None, 0.5), lambda: self.desk.preview("S5", None, None, None, 0.5),
                       lambda: self.desk.close_trade("x"), lambda: self.desk.save_answer("signals", "{}")):
            with self.assertRaises(Refused):
                action()
        Watch(self.desk, lambda title, text: self.told.append(title)).look()
        self.assertEqual(self.told[-1], "TradeVex: Paper trading is stopped")
        self.assertEqual(self.path.read_bytes() if self.path.exists() else None, record)  # also an empty file stays as it was found
        self.assertEqual(self.files(), kept)

    def rewrite(self, sql: str) -> None:
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.executescript(f"DROP TRIGGER no_update; DROP TRIGGER no_delete; {sql}")


class BrokenRecordTests(RecordCase):
    def test_a_deleted_record(self) -> None:
        self.path.unlink()
        self.blocked("missing", f"{self.rows_before[0]} rows")
        self.assertFalse(self.path.exists())

    def test_a_deleted_record_without_any_copy(self) -> None:
        self.path.unlink()
        for file in self.copies.iterdir():
            file.unlink()
        self.blocked("missing", "no checked copy")

    def test_an_emptied_or_unreadable_record(self) -> None:
        for content in (b"", b"not a database" * 50):
            self.path.write_bytes(content)
            self.blocked("damaged")

    def test_a_shortened_record(self) -> None:
        self.rewrite("DELETE FROM journal WHERE seq > 8")  # its chain is still right
        self.assertEqual(Journal(self.path).verify()[0], 8)
        self.blocked("shortened or replaced")

    def test_a_replaced_record(self) -> None:
        self.path.unlink()
        for n in range(self.rows_before[0] + 5):  # valid and even longer
            Journal(self.path).add("account", f"x{n}", {"n": n}, self.clock)
        self.blocked("shortened or replaced")

    def test_an_altered_record(self) -> None:
        self.rewrite("UPDATE journal SET payload = replace(payload, 'accepted', 'rejected')")
        self.blocked("altered")

    def test_lost_copies(self) -> None:
        for file in self.copies.iterdir():
            file.unlink()
        self.blocked("no checked copy")
        self.copies.rmdir()
        self.desk = self.build()
        self.assertIn("no checked copy", self.desk.run()["problem"])
        self.assertFalse(self.copies.exists())

    def test_a_damaged_newest_copy(self) -> None:
        newest = max(self.copies.iterdir())
        newest.write_bytes(b"damaged")
        self.desk = self.build()
        self.assertIsNone(self.desk.run()["problem"])  # an older copy still proves the history
        self.assertEqual(newest.read_bytes(), b"damaged")
        self.assertIn("damaged", str(self.desk.alerts()))

    def test_a_shortened_record_beside_a_damaged_copy(self) -> None:
        max(self.copies.iterdir()).write_bytes(b"damaged")
        self.rewrite("DELETE FROM journal WHERE seq > 1")
        self.blocked("damaged copy")  # only its name still tells that there was more

    def test_the_record_vanishes_or_changes_while_running(self) -> None:
        kept = self.path.read_bytes()
        self.path.unlink()
        with self.assertRaises(JournalError):
            self.desk.ledger.add("review", "auto:x", {"account": "auto", "day": "2026-12-31", "reason": "x"}, self.clock)
        self.assertFalse(self.path.exists())
        self.assertIn("missing", self.desk.run()["problem"])
        for n in range(self.rows_before[0]):
            Journal(self.path).add("account", f"x{n}", {"n": n}, self.clock)
        with self.assertRaises(JournalError):
            self.desk.ledger.add("review", "auto:x", {"account": "auto", "day": "2026-12-31", "reason": "x"}, self.clock)
        self.path.write_bytes(kept)
        self.assertIsNone(self.desk.run()["problem"])

    def test_a_missing_second_folder_warns_but_trades(self) -> None:
        self.desk.config["signals"] = {"backup_folders": [str(self.copies), str(self.path.parent / "usb")]}
        self.assertIsNone(self.desk.run()["problem"])
        self.assertIn("isn't there", str(self.desk.state["backup_notes"]))

    def test_only_the_real_record_uses_the_real_copies(self) -> None:
        self.assertEqual(folders({}, PATH), [FOLDER])
        self.assertEqual(folders({}, self.path), [self.copies])


class RecoveryTests(RecordCase):
    def finger(self, head: str) -> str:
        return head[:12]

    def newest(self) -> Path:
        return max(self.copies.glob("signal_ledger_rows_*.db"))

    def test_restoring_brings_every_trade_back_once(self) -> None:
        kept = self.files()
        self.path.write_bytes(b"ruined")
        self.blocked("damaged")
        for confirm in ("", "000000000000"):
            with self.assertRaises(JournalError):
                self.work().restore(self.newest().name, confirm, WHY)
        with self.assertRaises(JournalError):
            self.work().restore(self.newest().name, self.finger(self.rows_before[1]), "short")
        self.assertEqual((self.path.read_bytes(), self.files()), (b"ruined", kept))  # a refused recovery changes nothing
        aside = self.work().restore(self.newest().name, self.finger(self.rows_before[1]), WHY)
        self.assertEqual(aside.read_bytes(), b"ruined")
        for name, content in kept.items():
            self.assertEqual((self.copies / name).read_bytes(), content)
        self.assertTrue(Journal(self.path).contains_hash(self.rows_before[1]))
        self.assertIsNone(self.desk.run()["problem"])  # the same app goes on without a restart
        self.assertEqual((self.accepted(), len(self.desk.ledger.read()["recovery"])), (8, 2))
        self.assertEqual(self.desk.alerts(), [])

    def test_restoring_an_older_copy_needs_no_deletion(self) -> None:
        old = min(self.copies.iterdir())
        seen = Journal(old).verify()
        self.work().restore(old.name, self.finger(seen[1]), WHY)
        self.desk = self.build()
        self.assertIsNone(self.desk.run()["problem"])  # the newer copies were set aside by name, and still exist
        self.assertTrue(self.newest().exists())
        self.assertEqual(self.accepted(), 8)
        self.assertIsNone(self.build().run()["problem"])

    def test_a_new_record_is_refused_while_copies_exist(self) -> None:
        self.path.unlink()
        with self.assertRaises(JournalError):
            self.work().begin(WHY)
        for file in self.copies.iterdir():
            file.unlink()
        self.work().begin(WHY)
        self.assertIsNone(self.build().run()["problem"])

    def test_adopting_needs_the_right_fingerprint_and_a_sound_record(self) -> None:
        for file in self.copies.iterdir():
            file.unlink()
        with self.assertRaises(JournalError):
            self.work().adopt("000000000000", WHY)
        self.work().adopt(self.finger(self.rows_before[1]), WHY)
        self.assertIsNone(self.build().run()["problem"])
        self.rewrite("UPDATE journal SET payload = replace(payload, 'accepted', 'rejected')")
        with self.assertRaises(JournalError):
            self.work().adopt(self.finger(self.rows_before[1]), WHY)

    def test_the_command_reports_and_refuses(self) -> None:
        config = self.path.parent / "config.yaml"
        config.write_text(yaml.safe_dump({"signals": {"backup_folders": [str(self.copies)]}}), encoding="utf-8")
        self.path.unlink()
        out, err = io.StringIO(), io.StringIO()
        with patch.object(recover, "Ledger", lambda: Ledger(self.path)), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(recover.main(["--config", str(config), "status"]), 0)
            self.assertEqual(recover.main(["--config", str(config), "new", WHY]), 1)
            self.assertFalse(self.path.exists())
            self.assertEqual(recover.main(["--config", str(config), "restore", "--copy", self.newest().name, "--confirm", self.finger(self.rows_before[1]), WHY]), 0)
        self.assertIn(self.finger(self.rows_before[1]), out.getvalue())
        self.assertIn("Use restore", err.getvalue())

    def test_a_copy_never_overwrites_another(self) -> None:
        newest = self.newest()
        newest.write_bytes(b"damaged")
        made = back_up(self.path, self.copies)
        self.assertNotEqual(made, newest)
        self.assertEqual(newest.read_bytes(), b"damaged")


HOLD = "import sys,time; sys.path.insert(0, sys.argv[1]); from src.desk.alone import claim; print(claim(sys.argv[2]), flush=True); time.sleep(60)"


class OneWriterTests(RecordCase):
    def test_a_second_program_writes_nothing_and_a_crash_frees_the_record(self) -> None:
        release(self.desk.ledger.name)
        other = subprocess.Popen([sys.executable, "-c", HOLD, str(ROOT), self.desk.ledger.name], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(other.stdout.readline().strip(), "True")
            before = self.path.read_bytes()
            self.assertIn("Another TradeVex", self.desk.run()["problem"])
            with self.assertRaises(Refused):
                self.desk.open_trade("S5", None, None, None, 0.5)
            with self.assertRaises(JournalError):
                self.work().adopt(self.rows_before[1][:12], WHY)
            self.assertEqual(self.path.read_bytes(), before)
        finally:
            other.kill()
            other.wait(10)
            other.stdout.close()
        for _ in range(50):  # Windows needs a moment to clean up after a killed process
            if (problem := self.desk.run()["problem"]) is None:
                break
            time.sleep(0.1)
        self.assertIsNone(problem)

    def test_a_scan_cut_off_at_any_row_goes_on_without_duplicates(self) -> None:
        whole = {k: (s["decision"], s["quantity"]) for k, s in self.desk.ledger.read()["signal"].items()}
        for cut in (0, 1, 5, len(whole)):
            self.path, self.clock = self.path.parent / f"cut{cut}.db", at("2026-12-31T18:30")
            folder = self.path.parent / f"copies{cut}"
            Recovery(Ledger(self.path), [folder], self.clock).begin(WHY)
            self.desk, count = self.build(signals={"backup_folders": [str(folder)]}), 0
            real = self.desk.ledger.add

            def add(kind, key, payload, now):
                nonlocal count
                if kind in ("signal", "scan"):
                    if count == cut:
                        raise SystemExit  # as if the process was ended here
                    count += 1
                return real(kind, key, payload, now)
            self.desk.ledger.add = add
            with self.assertRaises(SystemExit):
                self.desk.run()
            self.desk = self.build(signals={"backup_folders": [str(folder)]})
            self.assertIsNone(self.desk.run()["problem"])
            self.assertEqual({k: (s["decision"], s["quantity"]) for k, s in self.desk.ledger.read()["signal"].items()}, whole, cut)

    def test_a_crash_in_the_middle_of_a_write_is_undone(self) -> None:
        crash = "import os,sqlite3,sys; db=sqlite3.connect(sys.argv[1],isolation_level=None); db.execute('PRAGMA cache_size=1'); db.execute('BEGIN IMMEDIATE'); " \
                "[db.execute('INSERT INTO journal (at,kind,key,payload,previous,hash) VALUES (?,?,?,?,?,?)',('x','signal',str(n),'y'*3000,'p','h')) for n in range(200)]; os._exit(1)"
        subprocess.run([sys.executable, "-c", crash, str(self.path)], timeout=30)
        self.assertTrue(Path(f"{self.path}-journal").exists())  # half a write is on disk
        self.desk = self.build()
        self.assertIsNone(self.desk.run()["problem"])
        self.assertTrue(Journal(self.path).contains_hash(self.rows_before[1]))
        self.assertEqual(self.accepted(), 8)

    def test_two_own_trades_at_once_can_not_pass_a_limit(self) -> None:
        self.desk.config["risk"] = {**LIMITS, "max_open_positions": 1}
        answers = []
        threads = [threading.Thread(target=lambda s=s: answers.append(self.desk.open_trade(s, None, None, None, 0.5)["accepted"])) for s in ("S5", "S6", "S7")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(answers), [False, False, True])


if __name__ == "__main__":
    unittest.main()

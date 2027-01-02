"""The supervisor with real processes: a small stand-in app that can be frozen, killed or stuck."""

import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from src.desk.alone import claim, release
from src.utils.supervisor import Patience, Process, Supervisor, ask

ROOT = Path(__file__).resolve().parents[1]
APP = '''
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
root, port, file, log, name, age, noted = sys.argv[1:8]
sys.path.insert(0, root)
from src.utils.supervisor import record_start
if noted == "yes": record_start(Path(file))
with open(log, "a") as f: f.write(f"{os.getpid()}\\n")
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"app": name, "pid": os.getpid(), "desk_beat_age": float(age)}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
class S(ThreadingHTTPServer): allow_reuse_address = False
S(("127.0.0.1", int(port)), H).serve_forever()
'''
QUICK = Patience(every=0.05, answer=3, failures=3, start=45, job=100, leave=5, quick=3, window=60, slow=30)


@unittest.skipUnless(sys.platform == "win32", "TradeVex is supervised on Windows")
class SupervisorTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder, self.told = Path(temp.name), []
        (self.folder / "app.py").write_text(APP, encoding="utf-8")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.file, self.log = self.folder / "process.json", self.folder / "started.txt"
        self.addCleanup(self.end)
        self.boss = self.supervisor()

    def command(self, name="tradevex", age="1", noted="yes") -> list[str]:
        return [sys.executable, str(self.folder / "app.py"), str(ROOT), str(self.port), str(self.file), str(self.log), name, age, noted]

    def supervisor(self, patience=QUICK, **options) -> Supervisor:
        return Supervisor(self.command(**options), self.port, self.file, self.folder, lambda title, text: self.told.append(title), patience)

    def pids(self) -> list[int]:
        return [int(x) for x in self.log.read_text().split()] if self.log.exists() else []

    def alive(self) -> list[int]:
        out = []
        for pid in self.pids():
            process = Process(pid)
            if process.started() is not None:
                out.append(pid)
            process.close()
        return out

    def end(self) -> None:
        for pid in self.alive():
            process = Process(pid)
            process.stop(5)
            process.close()

    def until(self, wanted: str, boss=None, seconds=60) -> list[str]:
        seen, last = [], time.monotonic() + seconds
        while time.monotonic() < last:
            seen.append((boss or self.boss).look())
            if seen[-1] == wanted:
                return seen
            time.sleep(0.05)
        self.fail(f"{wanted} never came: {seen[-10:]}, {self.told}")

    def freeze(self, pid: int) -> None:
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x0800, False, pid)
        ctypes.windll.ntdll.NtSuspendProcess(handle)
        ctypes.windll.kernel32.CloseHandle(handle)

    def test_it_starts_one_and_leaves_a_healthy_one_alone(self) -> None:
        self.assertEqual(self.boss.look(), "started")
        self.until("healthy")
        for _ in range(5):
            self.assertEqual(self.boss.look(), "healthy")
        self.assertEqual(len(self.pids()), 1)

    def test_a_frozen_app_keeps_its_port_and_is_still_replaced(self) -> None:
        self.until("healthy")
        first = self.pids()[0]
        self.boss.since -= 100  # past its start
        self.freeze(first)
        with socket.socket() as test:
            test.settimeout(2)
            self.assertEqual(test.connect_ex(("127.0.0.1", self.port)), 0)  # the old check saw nothing wrong
        seen = self.until("replaced")
        self.assertEqual(seen.count("doubtful"), 2)  # never after one slow answer
        self.until("healthy")
        self.assertEqual(len(self.alive()), 1)
        self.assertNotEqual(self.alive()[0], first)
        self.assertEqual(self.told, ["TradeVex was frozen and is restarted"])

    def test_a_stuck_daily_job_is_noticed_although_the_page_answers(self) -> None:
        boss = self.supervisor(age="101")
        self.until("replaced", boss)
        self.assertEqual(self.alive(), [])

    def test_a_crashed_app_comes_back_once(self) -> None:
        self.until("healthy")
        self.end()
        self.until("healthy")
        self.assertEqual((len(self.pids()), len(self.alive())), (2, 1))

    def test_a_new_supervisor_takes_over_a_running_app(self) -> None:
        self.until("healthy")
        again = self.supervisor()
        self.assertEqual(again.look(), "healthy")
        self.freeze(self.pids()[0])
        self.until("replaced", again)
        self.until("healthy", again)
        self.assertEqual(len(self.alive()), 1)

    def test_other_programs_are_never_stopped(self) -> None:
        for name, noted, answer in (("something else", "no", "other"), ("tradevex", "no", "stuck")):  # a stranger, and a TradeVex that a person started
            program = subprocess.Popen(self.command(name, "101", noted))
            try:
                self.assertTrue(self.opened())
                self.until(answer, self.supervisor())
                self.assertIsNone(program.poll())
                self.assertEqual(len(self.alive()), 1)
            finally:
                self.end()
                program.wait(5)
        frozen = subprocess.Popen(self.command(noted="no"))
        try:
            self.opened()
            self.freeze(self.pids()[-1])
            boss = self.supervisor()
            self.until("replaced", boss)  # it tried, and found nothing it may stop
            self.assertEqual(len(self.alive()), 1)
            self.assertIn("TradeVex doesn't answer", self.told)
        finally:
            self.end()
            frozen.wait(5)

    def opened(self) -> bool:
        last = time.monotonic() + 10
        while time.monotonic() < last:
            if ask(self.port, 1)["state"] in ("ours", "other"):
                return True
            time.sleep(0.05)
        return False

    def test_a_reused_process_number_is_not_trusted(self) -> None:
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.file.write_text(json.dumps({"pid": other.pid, "started": 12345}))
            self.assertIsNone(self.boss.mine())
            self.boss.replace("test")
            self.assertIsNone(other.poll())
        finally:
            other.kill()
            other.wait(5)

    def test_an_app_that_dies_at_once_is_not_started_without_end(self) -> None:
        boss = Supervisor([sys.executable, "-c", "pass"], self.port, self.file, self.folder, lambda title, text: self.told.append(title), QUICK)
        for _ in range(9):
            boss.look()
        self.assertEqual(len(boss.starts), 3)
        self.assertEqual(self.told, ["TradeVex keeps stopping"])

    def test_only_one_supervisor_per_port(self) -> None:
        hold = subprocess.Popen([sys.executable, "-c", "import sys,time; sys.path.insert(0, sys.argv[1]); from src.desk.alone import claim; print(claim(sys.argv[2]), flush=True); time.sleep(30)",
                                 str(ROOT), f"supervisor:{self.port}"], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(hold.stdout.readline().strip(), "True")
            self.assertFalse(self.boss.run(1))
            self.assertEqual(self.pids(), [])
        finally:
            hold.kill()
            hold.wait(5)
            hold.stdout.close()
        for _ in range(50):
            if free := claim(f"supervisor:{self.port}"):
                break
            time.sleep(0.1)
        self.assertTrue(free)
        release(f"supervisor:{self.port}")


if __name__ == "__main__":
    unittest.main()

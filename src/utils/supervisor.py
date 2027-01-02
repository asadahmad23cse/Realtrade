"""
Keeps one TradeVex running: starts it, notices when it is frozen, and replaces it.

An open port proves nothing, so the app is asked. Two things count as frozen: its page doesn't answer several times in
a row, or its daily job hasn't moved for a long time. Time in which the computer slept doesn't count.

- Only a process that this supervisor's app start has recorded is ever stopped, and only if its start time still fits.
  Another program on the port, or a TradeVex that a person started, is left alone and reported.
- A new copy starts only when the old process is gone and the port is free. There is one supervisor per port. Should
  two copies ever run, src/desk/alone.py lets only one of them write.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path

from src.desk.alone import awake, claim

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Patience:
    every: float = 30          # seconds between two looks
    answer: float = 20         # for one answer
    failures: int = 3          # in a row before the app counts as frozen
    start: float = 600         # for starting, which can take minutes on a busy computer
    job: float = 45 * 60       # the daily job looks at least every 15 minutes
    leave: float = 30          # for the old process to end
    quick: int = 3             # starts within `window` before it slows down
    window: float = 1800
    slow: float = 600


class Process:
    """A running process, known by its number and its start time, because Windows reuses numbers."""

    def __init__(self, pid: int):
        self.pid, self._handle = pid, None
        if sys.platform == "win32" and pid > 0:
            import ctypes

            self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            self._kernel.OpenProcess.restype = ctypes.c_void_p
            handle = self._kernel.OpenProcess(0x1000 | 0x0001 | 0x00100000, False, pid)  # query, terminate, wait
            self._handle = ctypes.c_void_p(handle) if handle else None

    def started(self) -> int | None:
        """Its start time, or None when it isn't running."""
        if self._handle is None:
            return None
        import ctypes

        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not self._kernel.GetProcessTimes(self._handle, *map(ctypes.byref, times)) or self._kernel.WaitForSingleObject(self._handle, 0) == 0:
            return None
        return times[0].value

    def stop(self, seconds: float) -> bool:
        """End it and wait until it is gone. SQLite undoes a half-written row by itself."""
        self._kernel.TerminateProcess(self._handle, 1)
        return self._kernel.WaitForSingleObject(self._handle, int(seconds * 1000)) == 0

    def close(self) -> None:
        if self._handle is not None:
            self._kernel.CloseHandle(self._handle)
            self._handle = None


def record_start(file: Path) -> None:
    """Called by the app's own process, so the supervisor knows exactly which one it may stop."""
    me = Process(os.getpid())
    part = file.with_suffix(".part")
    part.write_text(json.dumps({"pid": os.getpid(), "started": me.started()}), encoding="utf-8")
    part.replace(file)
    me.close()


def ask(port: int, seconds: float) -> dict:
    """What is on the port: state is free, ours, other or silent."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/terminal/health", timeout=seconds) as answer:
            found = json.loads(answer.read(10_000))
        if isinstance(found, dict) and found.get("app") == "tradevex":
            return {"state": "ours", **found}
        return {"state": "other"}
    except urllib.error.HTTPError:
        return {"state": "other"}
    except urllib.error.URLError as error:
        return {"state": "free" if isinstance(error.reason, ConnectionRefusedError) else "silent"}
    except (OSError, HTTPException):
        return {"state": "silent"}
    except ValueError:
        return {"state": "other"}


class Supervisor:
    def __init__(self, command: list[str], port: int, file: Path, folder: Path, tell: Callable[[str, str], None], patience: Patience = Patience()):
        self.command, self.port, self.file, self.folder, self.tell, self.patience = command, port, Path(file), folder, tell, patience
        self.failures, self.since, self.starts, self._told = 0, awake(), [], {}
        self.child: subprocess.Popen | None = None

    def _say(self, title: str, text: str) -> None:
        if awake() - self._told.get(title, -1e9) < 6 * 3600:
            return
        logger.warning("%s: %s", title, text)
        self._told[title] = awake()
        try:
            self.tell(title, text)
        except Exception as error:  # a missing notification must not stop the supervisor
            logger.warning("The alert wasn't shown (%s)", type(error).__name__)

    def mine(self) -> Process | None:
        """The recorded app process, if that very process still runs."""
        try:
            noted = json.loads(self.file.read_text(encoding="utf-8"))
            pid, started = int(noted["pid"]), int(noted["started"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        process = Process(pid)
        if process.started() == started:
            return process
        process.close()
        return None

    def start(self) -> bool:
        """Start the app, unless it was started too often lately."""
        now = awake()
        self.starts = [t for t in self.starts if now - t < self.patience.window]
        if len(self.starts) >= self.patience.quick and now - self.starts[-1] < self.patience.slow:
            self._say("TradeVex keeps stopping", "It is tried again every few minutes. See data/tradevex.log.")
            return False
        self.starts.append(now)
        self.since, self.failures = now, 0
        self.child = subprocess.Popen(self.command, cwd=self.folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        logger.info("Started TradeVex")
        return True

    def replace(self, why: str) -> None:
        """Stop the recorded process, and only that one. The next look starts a new one once the port is free."""
        process = self.mine()
        if process is None:
            self._say("TradeVex doesn't answer", f"{why}. It wasn't started automatically, so it was left alone. Close it yourself.")
            return
        try:
            gone = process.stop(self.patience.leave)
        finally:
            process.close()
        self.failures = 0
        logger.info("Process %s %s: %s", process.pid, "stopped" if gone else "couldn't be stopped", why)
        if gone:
            self._say("TradeVex was frozen and is restarted", why)
        else:
            self._say("TradeVex is frozen and couldn't be stopped", why)

    def look(self) -> str:
        """One look and at most one action. Returns what was found."""
        found, patience = ask(self.port, self.patience.answer), self.patience
        state, young = found["state"], awake() - self.since < patience.start
        if state == "free":
            running = self.mine()
            if running:
                running.close()
            starting = self.child is not None and self.child.poll() is None
            if (running or starting) and young:
                return "starting"
            if running:
                self.replace("It never opened its page")
            elif starting:  # it hangs before it could note its number
                self.child.kill()
                self.child.wait(patience.leave)
            elif self.start():
                return "started"
            return "waiting"
        if state == "other":
            self.failures = 0
            self._say("TradeVex can't start", f"Another program uses port {self.port}. It was left alone.")
            return "other"
        stuck = state == "ours" and (found.get("desk_beat_age") or 0) > patience.job
        if state == "ours" and not stuck:
            self.failures = 0
            return "healthy"
        self.failures += 1
        if self.failures < patience.failures or (state == "silent" and young and self.child is not None):
            return "doubtful"
        if stuck:
            process = self.mine()
            same = process is not None and process.pid == found.get("pid")
            if process:
                process.close()
            if not same:
                self._say("TradeVex's daily job is stuck", "It wasn't started automatically, so it was left alone. Restart it yourself.")
                return "stuck"
        self.replace("Its daily job stopped moving" if stuck else "Its page didn't answer")
        return "replaced"

    def run(self, looks: int | None = None) -> bool:
        """Look forever. Returns False at once if another supervisor already does."""
        if not claim(f"supervisor:{self.port}"):
            return False
        while looks is None or looks > 0:
            try:
                self.look()
            except Exception:  # one failed look must not end the watch
                logger.exception("A look at TradeVex failed")
            looks = None if looks is None else looks - 1
            time.sleep(self.patience.every)
        return True

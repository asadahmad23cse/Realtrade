"""
Starts TradeVex without a window, for the Windows task "TradeVex paper". Paper only, like the app itself.

Windows runs this at sign-in and every five minutes. It does nothing while the address is in use, so a crash is
repaired within minutes and two copies never run. The log is data/tradevex.log; the one before it is kept too.
"""

from __future__ import annotations

import os
import runpy
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG, BIGGEST = ROOT / "data/tradevex.log", 5_000_000


def running(port: int = 8000) -> bool:
    with socket.socket() as test:
        test.settimeout(2)
        return test.connect_ex(("127.0.0.1", port)) == 0


if __name__ == "__main__" and not running():
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    LOG.parent.mkdir(exist_ok=True)
    if LOG.exists() and LOG.stat().st_size > BIGGEST:
        LOG.replace(LOG.with_suffix(".old.log"))
    sys.stdout = sys.stderr = LOG.open("a", encoding="utf-8", buffering=1)
    sys.argv = ["main.py", "--mode", "dashboard"]
    runpy.run_path(str(ROOT / "main.py"), run_name="__main__")

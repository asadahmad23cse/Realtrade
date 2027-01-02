"""
Keeps TradeVex running without a window, for the Windows task "TradeVex paper". Paper only, like the app itself.

Windows runs this at sign-in and every five minutes. The first one stays as the supervisor (src/utils/supervisor.py),
later ones end at once. The app runs as a separate process, so a frozen app can be replaced.
Logs: data/tradevex.log (the app) and data/supervisor.log. The ones before them are kept too.
"""

from __future__ import annotations

import logging
import os
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIGGEST = 5_000_000


def log(name: str):
    path = ROOT / "data" / f"{name}.log"
    path.parent.mkdir(exist_ok=True)
    if path.exists() and path.stat().st_size > BIGGEST:
        path.replace(path.with_suffix(".old.log"))
    return path.open("a", encoding="utf-8", buffering=1)


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from src.utils.supervisor import Supervisor, record_start

    note, config = ROOT / "data/tradevex_process.json", sys.argv[sys.argv.index("--config") + 1] if "--config" in sys.argv else "config.yaml"
    if "--app" in sys.argv:
        sys.stdout = sys.stderr = log("tradevex")
        record_start(note)
        sys.argv = ["main.py", "--mode", "dashboard", "--config", config]
        runpy.run_path(str(ROOT / "main.py"), run_name="__main__")
    else:
        import yaml  # type: ignore[import]

        from src.desk.alone import claim
        from src.desk.watch import notify

        port = int(yaml.safe_load(Path(config).read_text(encoding="utf-8"))["dashboard"]["port"])
        if claim(f"supervisor:{port}"):  # before the log is opened, which only one may move
            logging.basicConfig(stream=log("supervisor"), level=logging.INFO, format="%(asctime)s %(message)s")
            Supervisor([sys.executable, str(Path(__file__).resolve()), "--app", "--config", config], port, note, ROOT, notify).run()

"""Web addresses of the terminal. Every one is GET: no page can place, register or change anything."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse

from src.dashboard.terminal import quant
from src.dashboard.terminal.nse import NoData
from src.dashboard.terminal.service import Terminal

logger = logging.getLogger(__name__)
PAGE = Path(__file__).parents[1] / "static/terminal/index.html"
# Scripts, styles and data may only come from this computer.
HEADERS = {"Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
           "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"}
SYMBOL = Query(pattern=r"^[A-Z0-9&-]{1,20}$")

router = APIRouter()
terminal = Terminal()


def warm() -> None:
    """Read the daily files in the background, so the first page doesn't wait for them."""
    def work() -> None:
        try:
            terminal.nse.load()
        except Exception as error:
            logger.warning("NSE daily files: %s", error)
    threading.Thread(target=work, daemon=True).start()
    threading.Thread(target=quant.ready, daemon=True).start()


def page() -> HTMLResponse:
    return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers=HEADERS)


def _answer(make, *args):
    try:
        return make(*args)
    except NoData as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


@router.get("/api/terminal/status")
def status():
    return terminal.status()


@router.get("/api/terminal/indices")
def indices():
    return terminal.indices()


@router.get("/api/terminal/overview")
def overview():
    return _answer(terminal.overview)


@router.get("/api/terminal/scanner")
def scanner():
    return _answer(terminal.scanner)


@router.get("/api/terminal/candles")
def candles(symbol: str = SYMBOL, frame: str = Query("1D", pattern="^(5m|15m|1h|1D|1W)$")):
    return _answer(terminal.candles, symbol, frame)


@router.get("/api/terminal/quant")
def quant_study(symbol: str = SYMBOL):
    return _answer(terminal.quant, symbol)


@router.get("/api/terminal/indicators")
def indicators(symbol: str = SYMBOL, frame: str = Query("1D", pattern="^(5m|15m|1h|1D|1W)$")):
    return _answer(terminal.indicators, symbol, frame)


@router.get("/api/terminal/signals")
def signals(symbols: str = Query(pattern=r"^[A-Z0-9&,-]{1,420}$")):
    return _answer(terminal.signals, symbols.split(",")[:20])


@router.get("/api/terminal/benchmark")
def benchmark():
    return terminal.yahoo.benchmark()


@router.get("/api/terminal/company")
def company(symbol: str = SYMBOL):
    return _answer(terminal.company, symbol)


@router.get("/api/terminal/profile")
def profile(symbol: str = SYMBOL):
    return terminal.yahoo.profile(symbol)


@router.get("/api/terminal/portfolio")
def portfolio():
    return terminal.portfolio()


@router.get("/api/terminal/risk")
def risk():
    return terminal.risk()


@router.get("/api/terminal/plan")
def plan(capital: float, entry: float, stop: float, risk_pct: float, symbol: str = SYMBOL):
    return _answer(terminal.plan, symbol, capital, entry, stop, risk_pct)


@router.get("/api/terminal/experiment")
def experiment():
    return terminal.experiment()


@router.get("/api/terminal/research")
def research():
    return terminal.research()


@router.get("/api/terminal/journal")
def journal():
    return terminal.decisions()


@router.get("/api/terminal/assistant")
def assistant():
    return terminal.assistant()


@router.get("/api/terminal/system")
def system():
    return terminal.system()

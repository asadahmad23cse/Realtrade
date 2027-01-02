"""
Web addresses of the terminal. Pages read with GET. The few POST addresses add to the paper record only: scan now, open
or close a manual paper trade, and save or ask for Claude's view. None can reach a broker or change a limit.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from src.dashboard.terminal import quant
from src.dashboard.terminal.nse import NoData
from src.dashboard.terminal.service import Terminal
from src.experiment.journal import JournalError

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
    if (terminal.config.get("signals") or {}).get("automatic", True):
        terminal.desk.keep_running()
    if (terminal.config.get("prices") or {}).get("upstox") is True:
        from src.desk.compare import Comparison
        from src.desk.watch import notify

        Comparison(terminal.desk, tell=notify).keep_running()


def page() -> HTMLResponse:
    return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers=HEADERS)


def _answer(make, *args):
    try:
        return make(*args)
    except NoData as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except JournalError as error:
        raise HTTPException(503, str(error)) from None


@router.get("/api/terminal/health")
def health():
    return terminal.health()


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


# ---- signals and paper trades ----

def own_page(request: Request) -> None:
    """Only TradeVex's own pages may write. Another website can't set this header, and its origin differs."""
    origin = request.headers.get("origin")
    if request.headers.get("x-tradevex") != "1" or (origin and urlsplit(origin).netloc != request.headers.get("host")):
        raise HTTPException(403, "This can only be done from a TradeVex page")


WRITE = [Depends(own_page)]
KIND = Field(pattern="^(signals|brief)$")


class Trade(BaseModel):
    symbol: str = Field(pattern=r"^[A-Z0-9&-]{1,20}$")
    stop: float | None = Field(None, gt=0, lt=1e7)
    target: float | None = Field(None, gt=0, lt=1e7)
    hold: int | None = Field(None, ge=1, le=250)
    risk: float = Field(0.5, ge=0.05, le=5)
    note: str = Field("", max_length=500)


class Key(BaseModel):
    id: str = Field(min_length=5, max_length=80)


class Answer(BaseModel):
    kind: str = KIND
    text: str = Field(min_length=2, max_length=60_000)


class Question(BaseModel):
    kind: str = KIND


@router.get("/api/terminal/desk")
def desk():
    return _answer(terminal.signal_desk)


@router.get("/api/terminal/desk/signal")
def desk_signal(id: str = Query(min_length=5, max_length=80)):
    return _answer(terminal.desk.detail, id)


@router.get("/api/terminal/desk/question")
def desk_question(kind: str = Query(pattern="^(signals|brief)$")):
    return {"text": _answer(terminal.desk.question, kind)}


@router.get("/api/terminal/desk/preview")
def desk_preview(symbol: str = SYMBOL, stop: float | None = None, target: float | None = None, hold: int | None = None, risk: float = 0.5):
    return _answer(terminal.desk.preview, symbol, stop, target, hold, risk)


@router.post("/api/terminal/desk/scan", dependencies=WRITE)
def desk_scan():
    return terminal.desk.run(again=True)


@router.post("/api/terminal/desk/trade", dependencies=WRITE)
def desk_trade(trade: Trade):
    return _answer(terminal.desk.open_trade, trade.symbol, trade.stop, trade.target, trade.hold, trade.risk, trade.note)


@router.post("/api/terminal/desk/close", dependencies=WRITE)
def desk_close(key: Key):
    return _answer(terminal.desk.close_trade, key.id)


@router.post("/api/terminal/desk/answer", dependencies=WRITE)
def desk_answer(answer: Answer):
    return _answer(terminal.desk.save_answer, answer.kind, answer.text)


@router.post("/api/terminal/desk/ask", dependencies=WRITE)
def desk_ask(question: Question):
    return _answer(terminal.desk.ask_claude, question.kind)

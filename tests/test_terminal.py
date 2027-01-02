"""The terminal: honest about its data, blind before decisions, and unable to act."""

import json
import math
import re
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

from src.dashboard import api
from src.dashboard.terminal import clock, routes
from src.dashboard.terminal.nse import NoData, Nse
from src.dashboard.terminal.service import Terminal
from src.dashboard.terminal.yahoo import Yahoo
from src.desk import rules
from src.risk.portfolio import PortfolioTracker
from tests.test_results_drift import StoppingTests, app, drift, ist

STATIC = Path(routes.PAGE).parent
SATURDAY = ist("2027-01-02T10:00")
CONFIG = {"risk": {"max_daily_drawdown_pct": 5.0, "max_open_positions": 8, "max_position_size_pct": 5.0, "max_indian_exposure_pct": 40.0,
                   "correlation_threshold": 0.7, "var_limit_pct": 3.0}}


def write_prices(folder: Path, sessions: int = 300) -> None:
    """Three invented shares. AAA splits 2 for 1 near the end; BBB is hardly traded; CCC is new."""
    days = pd.bdate_range(end="2026-12-31", periods=sessions)
    rows = []
    for n, day in enumerate(days):
        half = 0.5 if n >= sessions - 10 else 1.0
        rows.append((day, "AAA", "EQ", "INE001A01011", 200 * half, 1000 / half, 5e8))
        rows.append((day, "BBB", "EQ", "INE002A01011", 50.0 + n * 0.01, 10, 1e5))
        if n >= sessions - 30:
            rows.append((day, "CCC", "BE", "INE003A01011", 80.0, 1e5, 9e7))
    frame = pd.DataFrame(rows, columns=["date", "symbol", "series", "isin", "close", "volume", "turnover"])
    for name, by in (("open", 1.0), ("high", 1.01), ("low", 0.99)):
        frame[name] = frame["close"] * by
    frame["prev_close"] = frame.groupby("symbol")["close"].shift(1).fillna(frame["close"])
    for folder_name in ("prices", "actions"):
        (folder / folder_name).mkdir(exist_ok=True)
    action = pd.DataFrame([("AAA", "EQ", days[-10], "FACE VALUE SPLIT FROM RS 10 TO RS 5")], columns=["symbol", "series", "ex_date", "purpose"])
    for year, part in frame.groupby(frame["date"].dt.year):
        part.to_csv(folder / "prices" / f"{year}.csv.gz", index=False)
        action[action["ex_date"].dt.year == year].to_csv(folder / "actions" / f"{year}.csv.gz", index=False)


@lru_cache(maxsize=1)
def prices() -> tuple[tempfile.TemporaryDirectory, Nse]:
    """Written and read once, because nothing changes it."""
    temp = tempfile.TemporaryDirectory()
    write_prices(Path(temp.name))
    return temp, Nse(Path(temp.name) / "prices", Path(temp.name) / "actions")


def bars(closes, start="2027-01-01 09:15") -> pd.DataFrame:
    index = pd.date_range(start, periods=len(closes), freq="5min", tz="Asia/Kolkata").tz_convert("UTC")
    return pd.DataFrame({"Open": 10.0, "High": 11.0, "Low": 9.0, "Close": closes, "Volume": 5.0}, index=index)


class TerminalCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.terminal = Terminal(prices()[1], Yahoo(download=lambda *a, **k: bars([10.0, 10.5, math.nan])),
                                 lambda: SATURDAY, self.folder / "none.db", self.folder / "heads.txt", ledger=self.folder / "signals.db")
        self.terminal.connect(None, PortfolioTracker(initial_capital=100_000.0), CONFIG)


class PriceTests(TerminalCase):
    def test_split_is_not_shown_as_a_crash(self) -> None:
        closes = [c[4] for c in self.terminal.candles("AAA", "1D")["candles"]]
        self.assertEqual((min(closes), max(closes)), (100.0, 100.0))
        self.assertEqual(self.terminal.company("AAA")["actions"][0]["kind"], "split")

    def test_scanner_explains_each_share(self) -> None:
        rows = {r["symbol"]: r for r in self.terminal.scanner()["rows"]}
        self.assertEqual((rows["AAA"]["studied"], rows["AAA"]["flags"]), (True, []))
        self.assertIn("Hard to trade", rows["BBB"]["flags"])
        self.assertEqual((rows["CCC"]["studied"], rows["CCC"]["flags"]), (False, ["Restricted trading", "Hard to trade", "Short history"]))
        self.assertIsNone(rows["CCC"]["year"])
        self.assertIsNone(self.terminal.company("CCC")["checks"][2]["passed"])  # unknown, not "no"

    def test_missing_files_are_explained(self) -> None:
        with self.assertRaisesRegex(NoData, "No NSE daily files"):
            Nse(self.folder / "empty", self.folder / "actions").load()
        with self.assertRaisesRegex(NoData, "can't be adjusted"):
            Nse(prices()[1].folder, self.folder / "empty").load()

    def test_unfinished_yahoo_bar_is_dropped(self) -> None:
        out = self.terminal.candles("AAA", "5m")
        self.assertEqual([c[4] for c in out["candles"]], [10.0, 10.5])
        json.dumps(out, allow_nan=False)

    def test_yahoo_failure_keeps_the_last_answer_and_says_so(self) -> None:
        now, state = [0.0], {"fail": False}

        def download(*args, **options):
            if state["fail"]:
                raise OSError("no connection")
            return bars([10.0])
        yahoo = Yahoo(download=download, clock=lambda: now[0])
        self.assertNotIn("old_answer", yahoo.candles("AAA", "5m"))
        state["fail"], now[0] = True, 1000.0
        kept = yahoo.candles("AAA", "5m")
        self.assertTrue(kept["old_answer"] and kept["candles"])
        self.assertEqual(yahoo.candles("BBB", "5m"), {"error": "no connection"})

    def test_yahoo_is_missing_only_after_it_was_asked(self) -> None:
        def state() -> tuple:
            source = next(s for s in self.terminal.sources() if s["id"] == "yahoo")
            return source["state"], source["label"]
        self.assertEqual(state(), ("off", "Not loaded yet"))
        self.terminal.yahoo = Yahoo(download=lambda *a, **k: pd.DataFrame())
        self.assertTrue(self.terminal.indices()["error"])
        self.assertEqual(state(), ("unavailable", "Unavailable"))

    def test_old_chart_address_survives_a_missing_close(self) -> None:
        with patch("yfinance.download", lambda *a, **k: bars([10.0, math.nan])):
            answer = TestClient(api.app).get("/api/chart-data?ticker=AAA.NS&interval=5m")
        self.assertEqual(answer.status_code, 200)


class ClockTests(unittest.TestCase):
    def test_market_phases(self) -> None:
        for at, phase in (("2027-01-04T08:59", "closed"), ("2027-01-04T09:05", "pre-open"), ("2027-01-04T09:15", "open"), ("2027-01-04T15:35", "auction"),
                          ("2027-01-04T15:55", "post-close"), ("2027-01-04T16:00", "closed"), ("2027-01-26T11:00", "closed"), ("2027-01-02T11:00", "closed")):
            self.assertEqual(clock.market(ist(at))["phase"], phase, at)

    def test_freshness_comes_from_the_price_date_and_is_never_live(self) -> None:
        monday = ist("2027-01-04T11:00")
        for day, moving, state in ((None, True, "unavailable"), (date(2026, 12, 31), False, "stale"), (date(2027, 1, 1), False, "eod"), (date(2027, 1, 4), True, "delayed")):
            self.assertEqual(clock.freshness(day, monday, moving)["state"], state)


class AccountTests(TerminalCase):
    def test_unknown_is_not_zero(self) -> None:
        out = self.terminal.portfolio()
        self.assertEqual((out["traded"], out["value"]), (False, 100_000.0))
        for name in ("total_return_pct", "sharpe", "win_rate", "profit_factor", "max_drawdown_pct"):
            self.assertIsNone(out[name], name)
        self.assertEqual(self.terminal.risk()["limits"][-1]["state"], "unknown")

    def test_an_old_replay_is_never_shown_for_a_changed_rule(self) -> None:
        self.assertEqual(set(self.terminal.signal_desk()["replay"]["strategies"]), set(rules.STRATEGIES))
        with patch.dict(rules.STRATEGIES, momentum=replace(rules.STRATEGIES["momentum"], hold=15, version=2)):
            self.assertEqual(set(self.terminal.signal_desk()["replay"]["strategies"]), set(rules.STRATEGIES) - {"momentum"})
        with patch("src.desk.measure.METHOD", 99):  # measured in another way
            self.assertEqual(self.terminal.signal_desk()["replay"]["strategies"], {})

    def test_plan_keeps_to_both_limits(self) -> None:
        small = self.terminal.plan("AAA", 100_000, 100, 90, 0.2)
        self.assertEqual(small["quantity"], 20)  # 200 rupees of loss, 10 a share
        capped = self.terminal.plan("AAA", 100_000, 100, 99, 5)
        self.assertEqual((capped["quantity"], capped["size_pct"]), (50, 5.0))
        self.assertGreater(capped["loss_at_stop"], 50)  # costs come on top
        self.assertFalse(capped["tests"][-1]["passed"])  # no rule is validated
        none = self.terminal.plan("AAA", 1_000, 100, 90, 0.1)
        self.assertEqual((none["quantity"], none["value"], none["break_even"], none["tests"][0]["passed"]), (0, 0, None, False))

    def test_plan_refuses_impossible_numbers(self) -> None:
        for numbers in ((math.nan, 100, 90, 1), (1000, math.inf, 90, 1), (1000, 100, 100, 1), (1000, 100, 90, -1), (1000, 100, 90, 101)):
            with self.assertRaises(ValueError):
                self.terminal.plan("AAA", *numbers)


class AddressTests(TerminalCase):
    def setUp(self) -> None:
        super().setUp()
        swap = patch.object(routes, "terminal", self.terminal)
        swap.start()
        self.addCleanup(swap.stop)
        self.client = TestClient(api.app)

    def test_addresses_read_except_the_paper_record(self) -> None:
        mine = {path: set(found) for path, found in api.app.openapi()["paths"].items() if path.startswith("/api/terminal/")}
        writing = {f"/api/terminal/desk/{name}" for name in ("scan", "trade", "close", "answer", "ask")}
        self.assertEqual({p for p, ways in mine.items() if ways == {"post"}}, writing)
        for path, ways in mine.items():
            if path in writing:  # another site can't send these: it lacks the header, or the browser names its origin
                for headers in ({}, {"X-TradeVex": "1", "Origin": "https://example.com"}):
                    self.assertEqual(self.client.post(path, json={}, headers=headers).status_code, 403, path)
                continue
            self.assertEqual(ways, {"get"}, path)
            self.assertEqual([self.client.request(way, path).status_code for way in ("POST", "PUT", "PATCH", "DELETE")], [405] * 4, path)

    def test_answers_are_valid_json(self) -> None:
        for name in ("status", "indices", "overview", "scanner", "candles?symbol=AAA&frame=1W", "company?symbol=CCC", "portfolio", "risk", "experiment",
                     "research", "journal", "assistant", "system", "plan?symbol=AAA&capital=1000&entry=100&stop=90&risk_pct=1", "indicators?symbol=BBB&frame=1D", "signals?symbols=AAA,BBB,ZZZ"):
            answer = self.client.get(f"/api/terminal/{name}")
            self.assertEqual(answer.status_code, 200, name)
            json.loads(answer.text, parse_constant=lambda text: self.fail(f"{name}: {text}"))

    def test_bad_requests_are_explained(self) -> None:
        for name, code in (("candles?symbol=ZZZ", 404), ("candles?symbol=../x", 422), ("candles?symbol=AAA&frame=1m", 422), ("quant?symbol=ZZZ", 404), ("quant?symbol=CCC", 422), ("indicators?symbol=CCC&frame=1W", 422),
                           ("plan?symbol=AAA&capital=nan&entry=1&stop=1&risk_pct=1", 422)):
            self.assertEqual(self.client.get(f"/api/terminal/{name}").status_code, code, name)

    def test_page_allows_only_its_own_files(self) -> None:
        page = self.client.get("/")
        self.assertIn("default-src 'self'", page.headers["content-security-policy"])
        self.assertEqual(self.client.get("/classic").status_code, 200)

    def test_page_scripts_write_only_to_the_paper_record(self) -> None:
        code = "".join(p.read_text(encoding="utf-8") for p in STATIC.glob("*.js"))
        for bad in ("innerHTML", "insertAdjacentHTML", "document.write", "eval(", "XMLHttpRequest", "WebSocket", "sendBeacon", "https://cdn"):
            self.assertNotIn(bad, code)
        self.assertEqual((len(re.findall(r"\bfetch\(", code)), code.count("method:")), (1, 1))
        self.assertEqual(set(re.findall(r"\bsend\('([^']+)'", code)) - {"scan", "trade", "close", "answer", "ask"}, set())
        self.assertNotRegex((STATIC / "index.html").read_text(encoding="utf-8"), r"<script(?![^>]*src=)|style=|https?://")

    def test_every_named_import_exists(self) -> None:
        # Without a build step, a missing export would stop the whole page.
        for path in STATIC.glob("*.js"):
            for names, source in re.findall(r"import \{([^}]+)\} from '\./([^']+)'", path.read_text(encoding="utf-8")):
                text = (STATIC / source).read_text(encoding="utf-8")
                for name in names.split(","):
                    self.assertRegex(text, rf"export (async )?(function|const|class|let) {re.escape(name.strip())}\b|export const [^;]*\b{re.escape(name.strip())} =", f"{path.name}: {name}")


class BlindingTests(StoppingTests):
    """What the server sends must not depend on hidden results, so no page, file or prompt can give them away."""

    def answers(self) -> dict:
        terminal = Terminal(prices()[1], Yahoo(download=lambda *a, **k: bars([10.0])), lambda: ist("2027-06-20T09:00"),
                            self.journal.path, self.folder / "heads.txt", ledger=self.folder / "signals.db")
        terminal.connect(None, PortfolioTracker(initial_capital=100_000.0), CONFIG)
        names = ("status", "overview", "scanner", "portfolio", "risk", "experiment", "research", "decisions", "assistant", "system")
        return {n: getattr(terminal, n)() for n in names} | {"company": terminal.company("AAA")}

    def test_profit_and_loss_give_the_same_answers(self) -> None:
        seen = []
        for effect in (0.25, -0.25):
            with self.subTest(effect=effect):
                self.tearDown()
                self.doCleanups()
                self.setUp()
                self.add_season(self.periods[0], effect)
                before = self.journal.verify()
                seen.append(json.dumps(self.answers(), default=str, sort_keys=True))
                self.assertEqual(self.journal.verify(), before)
        self.assertEqual(seen[0], seen[1])

    def test_no_company_is_named_with_its_group_or_score(self) -> None:
        self.add_season(self.periods[0], 0.1)
        out = self.answers()
        about = [r for r in out["decisions"]["rows"] if r["kind"] == "Experiment"]
        self.assertTrue(about)
        by_kind: dict[str, set] = {}
        for row in about:
            if row["subject"].startswith(drift.event_id(self.periods[0], f"{self.periods[0]}-0")[:5]):
                by_kind.setdefault(row["title"], set()).add(row["detail"])
        for title in ("Decision locked", "Trade finished"):  # strong and ordinary companies read the same
            self.assertEqual(len(by_kind[title]), 1, by_kind[title])
        text = json.dumps(out, default=str)
        for word in ('"gross"', '"reaction"', '"advantage"', '"price_only"', "momentum_ok"):
            self.assertNotIn(word, text)
        self.assertIsNone(out["experiment"]["result"])


# The parent's own tests run in test_results_drift.
for _name in [n for n in dir(StoppingTests) if n.startswith("test_")]:
    setattr(BlindingTests, _name, None)
del StoppingTests

if __name__ == "__main__":
    unittest.main()

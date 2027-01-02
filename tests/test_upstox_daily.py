"""Upstox's daily prices beside the present ones: read-only, honest about gaps, and no influence on paper trading."""

import contextlib
import gzip
import io
import json
import math
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

import pandas as pd

from src.data.upstox_daily import EVENING, LATER, YAHOO, Bar, Reader, ReadOnly, Store, read_candles, read_quotes
from src.desk import compare
from src.desk.compare import Comparison, against, near, official, reason, verdict
from src.experiment.upstox_prices import INSTRUMENTS, PriceError, Upstox
from src.risk.broker_fees import BROKERS, fees_report, round_trip
from src.risk.india_charges import IST, delivery_charges
from tests.test_desk import LAST, DeskCase, at

NEXT = date(2027, 1, 1)  # a trading day in India
TOKEN = "an-invented-token"


def stamp(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST).timestamp() * 1000)


class Answer:
    def __init__(self, body=None, status=200, raw=None):
        self.status_code, self.body, self.content = status, body, raw

    def json(self):
        if self.body is None:
            raise ValueError("no JSON")
        return self.body

    def raise_for_status(self):
        if self.status_code != 200:
            raise OSError(f"HTTP {self.status_code}")


class Service:
    """Answers as Upstox documents it, from the desk's invented prices."""

    def __init__(self, prices, symbols):
        self.prices, self.symbols, self.asked, self.day = prices, symbols, [], LAST
        self.quotes = self.candles = None  # an answer to give instead
        self.without, self.change = set(), {}

    def bar(self, symbol, day) -> list[float]:
        scale = self.change.get(symbol, 1.0)
        return [float(self.prices[n][symbol].loc[pd.Timestamp(day)]) * scale for n in ("open", "high", "low", "close")]

    def get(self, url, **options):
        self.asked.append((url, options))
        if url == INSTRUMENTS:
            rows = [{"segment": "NSE_EQ", "instrument_type": "EQ", "isin": f"INE{s}", "trading_symbol": s, "instrument_key": f"NSE_EQ|INE{s}"} for s in self.symbols]
            return Answer(raw=gzip.compress(json.dumps(rows).encode()))
        parts = urlsplit(url)
        if parts.path == "/v3/market-quote/quotes":
            if self.quotes:
                return self.quotes
            data = {}
            for key in parse_qs(parts.query)["instrument_key"][0].split(","):
                symbol = key.removeprefix("NSE_EQ|INE")
                if symbol not in self.without:
                    o, h, l, c = self.bar(symbol, self.day)
                    data[f"NSE_EQ:{symbol}"] = {"instrument_token": key, "volume": 1000, "last_price": c, "ohlc": {"open": o, "high": h, "low": l, "close": c, "volume": 1, "ts": stamp(self.day)}}
            return Answer({"status": "success", "data": data})
        if self.candles:
            return self.candles
        _, _, _, key, _, _, last, first = unquote(parts.path).split("/")
        days = [d.date() for d in self.prices["close"].index if first <= d.date().isoformat() <= last]
        return Answer({"status": "success", "data": {"candles": [[f"{d}T00:00:00+05:30", *self.bar(key.removeprefix("NSE_EQ|INE"), d), 1000, 0] for d in reversed(days)]}})


class ReadingTests(unittest.TestCase):
    def quote(self, **changes) -> dict:
        row = {"instrument_token": "K", "volume": 10, "ohlc": {"open": 10.0, "high": 12.0, "low": 9.0, "close": 11.0, "ts": stamp(LAST)}}
        row["ohlc"] |= {k: v for k, v in changes.items() if k in row["ohlc"]}
        row |= {k: v for k, v in changes.items() if k not in row["ohlc"]}
        return {"status": "success", "data": {"NSE_EQ:X": row}}

    def test_a_quote_counts_only_for_its_own_day_and_if_it_makes_sense(self) -> None:
        self.assertEqual(read_quotes(self.quote(), LAST), {"K": Bar(10, 12, 9, 11, 10)})
        for wrong in ({"ts": stamp(date(2026, 12, 30))}, {"ts": stamp(NEXT)}, {"ts": None}, {"ts": "x"}, {"ts": 1e30}, {"open": 0}, {"close": None}, {"close": math.nan}, {"close": "11"},
                      {"high": 10.5}, {"low": 10.5}, {"close": -1}, {"open": True}, {"volume": None}, {"volume": -5}):
            self.assertEqual(read_quotes(self.quote(**wrong), LAST), {}, wrong)
        for body in ({}, [], None, {"status": "error"}, {"status": "success", "data": []}):
            with self.assertRaises(PriceError):
                read_quotes(body, LAST)

    def test_candles(self) -> None:
        body = lambda rows: {"status": "success", "data": {"candles": rows}}  # noqa: E731
        good = ["2026-12-31T00:00:00+05:30", 10, 12, 9, 11, 10, 0]
        self.assertEqual(read_candles(body([good, ["2026-12-30T00:00:00+05:30", 10, 8, 9, 11, 10, 0]])), {LAST: Bar(10, 12, 9, 11, 10)})
        self.assertEqual(read_candles(body([])), {})
        for bad in (body([["never", 10, 12, 9, 11, 10, 0]]), body([["2026-12-31T00:00:00+05:30", 10]]), body(None), {"status": "success"}, {"status": "error"}):
            with self.assertRaises(PriceError):
                read_candles(bad)

    def test_only_price_addresses_can_be_asked_and_no_redirect_is_followed(self) -> None:
        seen = []
        session = ReadOnly(SimpleNamespace(get=lambda url, **o: seen.append(o)))
        for url in ("https://api.upstox.com/v2/order/place", "https://api-hft.upstox.com/v3/order/place", "https://api.upstox.com/v2/user/profile", "http://api.upstox.com/v3/historical-candle/x",
                    "https://evil.test/v3/historical-candle/x", "https://api.upstox.com@evil.test/v3/historical-candle/x", INSTRUMENTS + "?x"):
            with self.assertRaises(PermissionError):
                session.get(url)
        self.assertEqual(seen, [])
        session.get("https://api.upstox.com/v3/historical-candle/x", allow_redirects=True)
        self.assertEqual(seen, [{"allow_redirects": False}])
        self.assertFalse(any(hasattr(session, name) for name in ("post", "put", "delete", "request")))

    def test_the_store_keeps_the_first_price(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "x/prices.db")
            self.assertEqual((store.readings(EVENING), store.bars(LAST, EVENING)), ({}, {}))
            self.assertFalse(store.path.exists())  # looking creates nothing
            store.save(LAST, EVENING, ["A", "B"], {"A": Bar(1, 2, 1, 2, 5, True)}, at("2026-12-31T18:30"))
            store.save(LAST, EVENING, ["A"], {"A": Bar(9, 9, 9, 9, 9)}, at("2026-12-31T19:30"))
            self.assertEqual(store.readings(EVENING), {LAST: ["A", "B"]})
            self.assertEqual(store.bars(LAST, EVENING), {"A": Bar(1, 2, 1, 2, 5, True)})


class ComparisonTests(DeskCase):
    def setUp(self) -> None:
        super().setUp()
        self.desk = self.build(prices={**self.desk.feed.prices}, )
        self.desk.config["prices"] = {"upstox": True}
        self.desk.run()
        self.desk.feed.loaded.nse_to = date(2026, 12, 30)  # so the last day came from Yahoo
        self.service = Service(self.desk.feed.prices, [f"S{n}" for n in range(12)])
        self.store, self.told = Store(self.path.parent / "prices.db"), []
        with patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": TOKEN}):
            self.api = Upstox(ReadOnly(self.service), sleep=lambda s: None)
        self.work = Comparison(self.desk, self.store, lambda: Reader(self.api), lambda *a: self.told.append(a))

    def test_an_evening_is_read_once_beside_yahoo(self) -> None:
        self.assertEqual(self.work.look(), "read")
        self.assertEqual(len(self.service.asked), 2)  # the list of shares and one request for all quotes
        for source in (EVENING, YAHOO):
            self.assertEqual(len(self.store.bars(LAST, source)), 12)
        self.assertEqual(self.work.look(), "up to date")
        self.assertEqual(len(self.service.asked), 2)
        found = compare.compare(self.store)[0]["against"]["Yahoo"]
        self.assertEqual((found["judged"], found["right"]["close"], found["missing"], found["differ"]), (12, 12, [], {}))

    def test_the_next_evening_also_reads_the_last_day_again(self) -> None:
        self.work.look()
        self.clock, self.service.day = at("2027-01-01T18:30"), NEXT
        self.assertEqual(self.work.look(), "read")
        self.assertEqual(list(self.store.readings(LATER)), [LAST])
        self.assertEqual(list(self.store.readings(EVENING)), [LAST, NEXT])
        self.assertEqual(compare.compare(self.store)[0]["against"]["Upstox later"]["right"]["close"], 12)

    def test_nothing_happens_unless_it_is_switched_on(self) -> None:
        for setting in ({}, {"prices": None}, {"prices": {"upstox": False}}, {"prices": {"upstox": "true"}}, {"prices": {"upstox": 1}}):
            self.desk.config.pop("prices", None)
            self.desk.config.update(setting)
            self.assertEqual(self.work.look(), "off")
        self.assertEqual(self.service.asked, [])
        self.assertFalse(self.store.path.exists())

    def test_paper_trading_is_never_touched(self) -> None:
        record, panel, state = self.path.read_bytes(), self.desk.feed.loaded, dict(self.desk.state)
        before = {name: table.copy() for name, table in panel.prices.items()}
        for broken in (None, Answer({"status": "success", "data": {}}), Answer(status=500), Answer(status=401), Answer(), Answer([1]), Answer(status=302)):
            self.service.quotes = broken
            self.work._tried.clear()
            self.work.look()
        self.assertEqual(self.path.read_bytes(), record)
        self.assertIs(self.desk.feed.loaded, panel)
        self.assertEqual(self.desk.state, state)
        for name, table in before.items():
            pd.testing.assert_frame_equal(panel.prices[name], table)

    def test_failures_are_told_once_and_never_saved_as_prices(self) -> None:
        for broken in (Answer({"status": "success", "data": {}}), Answer(status=500), Answer(status=429), Answer(status=401), Answer(), Answer([1]), Answer(status=302)):
            self.service.quotes = broken
            self.work._tried.clear()
            self.assertEqual(self.work.look(), "failed")
            self.assertNotIn(TOKEN, str(self.work.state))
        self.assertEqual(self.store.readings(EVENING), {})
        self.assertEqual(len(self.told), 1)
        self.assertNotIn(TOKEN, str(self.told))
        self.service.quotes = None
        self.work._tried.clear()
        self.assertEqual(self.work.look(), "read")
        self.assertIsNone(self.work.state["problem"])

    def test_a_refused_token_is_not_tried_again_that_day(self) -> None:
        self.service.quotes = Answer(status=401)
        self.work.look()
        asked = len(self.service.asked)
        self.assertEqual(self.work.look(), "given up for today")
        self.assertEqual(len(self.service.asked), asked)

    def test_a_missing_token_is_a_problem_not_a_crash(self) -> None:
        with patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": ""}):
            self.assertEqual(Comparison(self.desk, self.store).look(), "failed")

    def test_missing_shares_are_tried_again_and_then_count_as_missing(self) -> None:
        self.service.without = {"S3", "S4"}
        seen = [self.work.look() for _ in range(compare.TRIES)]
        self.assertEqual(seen, ["failed"] * (compare.TRIES - 1) + ["read"])
        found = compare.compare(self.store)[0]
        self.assertEqual((found["asked"], found["got"], found["against"]["Yahoo"]["missing"]), (12, 10, ["S3", "S4"]))

    def test_old_quotes_are_never_taken_for_today(self) -> None:
        self.service.day = date(2026, 12, 30)
        for _ in range(compare.TRIES + 2):
            self.work.look()
        self.assertEqual(self.store.readings(EVENING), {})

    def test_after_the_next_open_the_evening_is_lost(self) -> None:
        self.clock = at("2027-01-01T10:00")
        self.assertEqual(self.work.look(), "up to date")
        self.assertEqual(self.service.asked, [])

    def test_a_break_is_caught_up_with_candles_and_shown_as_missed(self) -> None:
        self.work.look()
        self.clock, self.service.day = at("2027-01-06T18:30"), date(2027, 1, 6)
        self.assertEqual(self.work.look(), "read")
        self.assertEqual(list(self.store.readings(LATER)), [LAST, NEXT, date(2027, 1, 4), date(2027, 1, 5)])
        self.assertIn("Evenings without a reading: 3", compare.report(compare.compare(self.store)))

    def test_many_shares_are_asked_in_parts(self) -> None:
        keys = {f"S{n}": f"NSE_EQ|INES{n}" for n in range(12)}
        with patch("src.data.upstox_daily.AT_ONCE", 5):
            self.assertEqual(len(Reader(self.api).evening(keys, LAST)), 12)
        self.assertEqual(len(self.service.asked), 3)


class JudgingTests(unittest.TestCase):
    def test_the_limit(self) -> None:
        self.assertTrue(near(1001.0, 1000.0))
        self.assertFalse(near(1001.2, 1000.0))
        self.assertTrue(near(5.01, 5.00))   # one paisa
        self.assertFalse(near(5.03, 5.00))

    def test_reasons(self) -> None:
        bar = Bar(100, 110, 90, 105, 1)
        self.assertIn("split", reason(Bar(50, 55, 45, 52.5, 1), bar))
        self.assertEqual(reason(Bar(100, 110, 90, 106, 1), bar), "only the close differs")
        self.assertIn("estimate", reason(Bar(100, 110, 90, 106, 1), Bar(100, 110, 90, 105, 1, True)))
        self.assertEqual(reason(Bar(103, 110, 90, 106, 1), bar), "unexplained")

    def test_a_missing_share_counts_as_wrong(self) -> None:
        bar = Bar(100, 110, 90, 105, 1)
        found = against(["A", "B", "C", "D"], {"A": bar, "D": bar}, {"A": bar, "B": bar})
        self.assertEqual((found["judged"], found["right"]["close"], found["missing"], found["only_here"]), (2, 1, ["B"], ["D"]))

    def days(self, count: int, judged: int, right: int) -> list[dict]:
        return [{"day": LAST + timedelta(days=n), "against": {"NSE": {"judged": judged, "right": {"close": right}, "missing": [], "differ": {}}}} for n in range(count)]

    def test_the_mark(self) -> None:
        self.assertTrue(verdict(self.days(10, 100, 99))[0])
        self.assertFalse(verdict(self.days(9, 100, 100))[0])
        self.assertFalse(verdict(self.days(10, 1000, 989))[0])
        self.assertFalse(verdict([{"against": {"Yahoo": {"judged": 1, "right": {"close": 1}}}}] * 20)[0])  # Yahoo proves nothing
        self.assertFalse(verdict([])[0])

    def test_nse_prices_are_compared_as_printed_on_the_day(self) -> None:
        # a 1:2 split on the second day: the prepared file restates the first day at half its price
        frame = pd.DataFrame({"company": ["c", "c"], "symbol": ["A", "A"], "split": [1.0, 0.5], "open": [50.0, 51.0], "high": [55.0, 56.0], "low": [45.0, 46.0], "close": [52.0, 53.0], "volume": [200.0, 200.0]},
                             index=pd.DatetimeIndex([LAST, NEXT]))
        found = official(SimpleNamespace(load=lambda: {"frame": frame}), [LAST, NEXT, date(2027, 1, 4)])
        self.assertEqual(found, {LAST: {"A": Bar(100, 110, 90, 104, 100)}, NEXT: {"A": Bar(51, 56, 46, 53, 200)}})


class FeeTests(unittest.TestCase):
    DAY = date(2027, 1, 4)

    def test_known_sums(self) -> None:
        zerodha, ten, twenty = (round_trip(b, 5000, 5000, self.DAY) for b in BROKERS)
        self.assertAlmostEqual(zerodha, delivery_charges("BUY", 5000, self.DAY).total + delivery_charges("SELL", 5000, self.DAY, demat_fee=True).total)
        self.assertAlmostEqual(twenty - ten, 2 * 10 * 1.18)
        self.assertAlmostEqual(ten - zerodha, 2 * 10 * 1.18 + 23.60 - 15.34)
        self.assertAlmostEqual(round_trip(BROKERS[2], 5000, 5000, self.DAY, sells=3) - twenty, 2 * 20 * 1.18)

    def test_the_report_counts_only_real_positions(self) -> None:
        signal = lambda **o: {"symbol": "A", "origin": "auto", "decision": "accepted", "quantity": 10, "close": 100.0, **o}  # noqa: E731
        book = {"signal": {"1": signal(), "2": signal(symbol="B"), "3": signal(symbol="C", decision="rejected"), "4": signal(symbol="D", origin="manual"), "5": signal(symbol="E")},
                "entry": {"2": {"price": 110.0}, "5": {"price": None}}, "exit": {"2": {"price": 120.0}}}
        text = fees_report(book, self.DAY)
        self.assertIn("2,100", text)
        self.assertEqual([name in text for name in ("A  ", "B  ", "C  ", "D  ", "E  ")], [True, True, False, False, False])
        self.assertEqual(fees_report({"signal": {}, "entry": {}, "exit": {}}, self.DAY), "No paper trades yet")


class SwitchTests(unittest.TestCase):
    def test_it_is_off_as_delivered_and_starts_nothing(self) -> None:
        import yaml

        from src.dashboard.terminal import routes
        config = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text(encoding="utf-8"))
        self.assertIs(config["prices"]["upstox"], False)
        started = []
        quiet = SimpleNamespace(config=config, desk=SimpleNamespace(keep_running=lambda: None), nse=SimpleNamespace(load=lambda: None))
        with patch.object(routes, "terminal", quiet), patch.object(routes.quant, "ready", lambda: None), patch.object(Comparison, "keep_running", lambda self: started.append(1)):
            routes.warm()
            self.assertEqual(started, [])
            quiet.config = {"prices": {"upstox": True}}
            routes.warm()
            self.assertEqual(started, [1])

    def test_the_command_connects_to_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder, patch.object(compare, "Store", lambda: Store(Path(folder) / "none.db")), patch("requests.Session.get", side_effect=AssertionError("connected")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(compare.main([]), 0)
        self.assertIn("No Upstox prices", out.getvalue())


if __name__ == "__main__":
    unittest.main()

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

from src.dashboard.terminal import clock
from src.data.upstox_daily import EVENING, LATER, YAHOO, Bar, Reader, ReadOnly, Store, read_candles, read_quotes
from src.desk import compare
from src.desk.compare import Comparison, against, near, official, reason, report, unusable, verdict
from src.experiment.upstox_prices import INSTRUMENTS, PriceError, Upstox
from src.risk.broker_fees import BROKERS, fees_report, round_trip
from src.risk.india_charges import IST, delivery_charges
from tests.test_desk import LAST, DeskCase, at

NEXT = date(2027, 1, 1)  # a trading day in India
TOKEN = "an-invented-token"


def stamp(day: date, hour: int = 9, minute: int = 15) -> int:
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST).timestamp() * 1000)


def trading_days(count: int) -> list[date]:
    return [d for n in range(3 * count) if clock.is_session(d := date(2027, 1, 4) + timedelta(days=n))][:count]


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
        self.without, self.change, self.row = set(), {}, {}  # row: symbol to fields to change in its quote
        self.last, self.isin = None, {}  # time of the last trade, and wrong ISINs in the list of shares

    def bar(self, symbol, day) -> list[float]:
        scale = self.change.get(symbol, 1.0)
        return [float(self.prices[n][symbol].loc[pd.Timestamp(day)]) * scale for n in ("open", "high", "low", "close")]

    def get(self, url, **options):
        self.asked.append((url, options))
        if url == INSTRUMENTS:
            rows = [{"segment": "NSE_EQ", "instrument_type": "EQ", "isin": self.isin.get(s, f"INE{s}"), "trading_symbol": s, "instrument_key": f"NSE_EQ|{self.isin.get(s, f'INE{s}')}"} for s in self.symbols]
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
                    data[f"NSE_EQ:{symbol}"] = {"instrument_token": key, "symbol": symbol, "last_trade_time": str(self.last or stamp(self.day, 15, 29)), "volume": 1000, "last_price": c, "ohlc": {"open": o, "high": h, "low": l, "close": c, "volume": 1, "ts": stamp(self.day)}} | self.row.get(symbol, {})
            return Answer({"status": "success", "data": data})
        if self.candles:
            return self.candles
        _, _, _, key, _, _, last, first = unquote(parts.path).split("/")
        days = [d.date() for d in self.prices["close"].index if first <= d.date().isoformat() <= last]
        return Answer({"status": "success", "data": {"candles": [[f"{d}T00:00:00+05:30", *self.bar(key.removeprefix("NSE_EQ|INE"), d), 1000, 0] for d in reversed(days)]}})


class ReadingTests(unittest.TestCase):
    def quote(self, **changes) -> dict:
        row = {"instrument_token": "K", "symbol": "X", "last_trade_time": str(stamp(LAST, 15, 29)), "volume": 10, "ohlc": {"open": 10.0, "high": 12.0, "low": 9.0, "close": 11.0, "ts": stamp(LAST)}}
        row["ohlc"] |= {k: v for k, v in changes.items() if k in row["ohlc"]}
        row |= {k: v for k, v in changes.items() if k not in row["ohlc"]}
        return {"status": "success", "data": {"NSE_EQ:X": row}}

    def test_a_quote_counts_only_for_its_own_day_and_if_it_makes_sense(self) -> None:
        names = {"K": "X"}
        self.assertEqual(read_quotes(self.quote(), names, LAST), ({"X": Bar(10, 12, 9, 11, 10)}, {}))
        self.assertEqual(read_quotes(self.quote(last_trade_time=stamp(LAST, 15, 39)), names, LAST)[1], {})  # also as a number, after the closing auction
        for wrong in ({"ts": stamp(date(2026, 12, 30))}, {"ts": stamp(NEXT)}, {"ts": None}, {"ts": "x"}, {"ts": 1e30}, {"open": 0}, {"close": None}, {"close": math.nan}, {"close": "11"},
                      {"high": 10.5}, {"low": 10.5}, {"close": -1}, {"open": True}, {"volume": None}, {"volume": -5}):
            bars, refused = read_quotes(self.quote(**wrong), names, LAST)
            self.assertEqual((bars, list(refused)), ({}, ["X"]), wrong)
        for body in ({}, [], None, {"status": "error"}, {"status": "success", "data": []}):
            with self.assertRaises(PriceError):
                read_quotes(body, names, LAST)

    def test_every_refusal_says_why(self) -> None:
        for change, why in (({"last_trade_time": str(stamp(date(2026, 12, 30), 15, 29))}, "no trade that day, the last was on 2026-12-30"), ({"volume": 0}, "no trade that day"), ({"last_trade_time": None}, "unreadable"),
                            ({"last_trade_time": ""}, "unreadable"), ({"symbol": "Y"}, "another share"), ({"symbol": None}, "another share"), ({"ts": stamp(NEXT)}, "belongs to 2027-01-01"), ({"close": -1}, "impossible"),
                            ({"instrument_token": "OTHER"}, "not in the answer"), ({"instrument_token": ["K"]}, "not in the answer")):
            bars, refused = read_quotes(self.quote(**change), {"K": "X"}, LAST)
            self.assertEqual(bars, {}, change)
            self.assertIn(why, refused["X"])
        for row in (None, 5, []):
            self.assertEqual(read_quotes({"status": "success", "data": {"a": row}}, {"K": "X"}, LAST), ({}, {"X": "not in the answer"}))

    def test_a_feed_that_stopped_during_the_day_is_refused(self) -> None:
        for hour, minute, fine in ((11, 0, False), (14, 59, False), (15, 0, True), (15, 40, True)):
            quote = self.quote(last_trade_time=str(stamp(LAST, hour, minute)))
            if fine:
                self.assertEqual(len(read_quotes(quote, {"K": "X"}, LAST)[0]), 1)
            else:
                with self.assertRaisesRegex(PriceError, "stop before the close"):
                    read_quotes(quote, {"K": "X"}, LAST)

    def test_candles(self) -> None:
        body = lambda rows: {"status": "success", "data": {"candles": rows}}  # noqa: E731
        good = ["2026-12-31T00:00:00+05:30", 10, 12, 9, 11, 10, 0]
        self.assertEqual(read_candles(body([good, ["2026-12-30T00:00:00+05:30", 10, 8, 9, 11, 10, 0], ["2026-12-29T00:00:00+05:30", 10, 12, 9, 11, 0, 0]])), {LAST: Bar(10, 12, 9, 11, 10)})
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
            store.save(LAST, EVENING, ["A", "B"], {"A": Bar(1, 2, 1, 2, 5, True)}, at("2026-12-31T18:30"), {"B": "suspended"})
            store.save(LAST, EVENING, ["A"], {"A": Bar(9, 9, 9, 9, 9)}, at("2026-12-31T19:30"))
            self.assertEqual(store.readings(EVENING), {LAST: ["A", "B"]})
            self.assertEqual((store.refused(LAST, EVENING), store.refused(NEXT, EVENING)), ({"B": "suspended"}, {}))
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

    def test_a_suspended_share_is_refused_and_named(self) -> None:
        self.service.row = {"S3": {"last_trade_time": str(stamp(date(2026, 12, 29), 15, 29))}}
        with patch.object(compare, "WHOLE", 0.9):
            self.assertEqual(self.work.look(), "read")
        self.assertNotIn("S3", self.store.bars(LAST, EVENING))
        self.assertIn("S3: no Upstox price (no trade that day, the last was on 2026-12-29)", report(compare.compare(self.store)))

    def test_a_wrong_mapping_is_refused_and_named(self) -> None:
        self.service.isin = {"S3": "INEOTHER"}
        self.service.symbols.remove("S4")
        self.assertEqual(self.work.look(), "read")
        self.assertEqual({s: self.store.refused(LAST, EVENING)[s] for s in ("S3", "S4")}, {"S3": "Upstox and NSE give different ISINs", "S4": "not in Upstox's list"})
        self.assertEqual(len(self.store.bars(LAST, EVENING)), 10)
        self.assertFalse(any("INEOTHER" in url for url, _ in self.service.asked))  # never asked for under the wrong name

    def test_two_swapped_shares_are_refused(self) -> None:
        self.service.row = {"S1": {"symbol": "S2"}, "S2": {"symbol": "S1"}}
        self.assertEqual(self.work.look(), "failed")
        self.assertIn("another share", self.work.state["problem"])

    def test_a_frozen_feed_is_never_saved(self) -> None:
        self.service.last = stamp(LAST, 11)
        for _ in range(compare.TRIES + 2):
            self.work.look()
        self.assertEqual(self.store.readings(EVENING), {})

    def test_many_shares_are_asked_in_parts(self) -> None:
        keys = {f"S{n}": f"NSE_EQ|INES{n}" for n in range(12)}
        with patch("src.data.upstox_daily.AT_ONCE", 5):
            self.assertEqual([len(part) for part in Reader(self.api).evening(keys, LAST)], [12, 0])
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
        self.assertEqual(reason(Bar(103, 110, 90, 105, 1), bar), "the close agrees")

    def test_each_share_ends_in_one_place(self) -> None:
        bar, high = Bar(100, 110, 90, 105, 1), Bar(100, 112, 90, 105, 1)
        found = against(["A", "B", "C", "D", "E"], {"A": bar, "D": bar, "E": high}, {"A": bar, "B": bar, "E": bar})
        self.assertEqual((found["judged"], found["right"], found["missing"], found["only_here"], found["neither"]), (3, {"open": 2, "high": 1, "low": 2, "close": 2}, ["B"], ["D"], ["C"]))
        self.assertEqual(list(found["differ"]), ["E"])  # a wrong high is a difference too, even if the close is right
        self.assertEqual(list(found["differ"]["E"][0]), ["high"])

    NAMES = [f"S{n}" for n in range(500)]
    BAR = Bar(100, 110, 90, 105, 1)

    def days(self, mine=None, nse=None, on=None, asked=None) -> list[dict]:
        """Sessions in which both sources have all 500 shares, unless told otherwise. `mine` and `nse` change the first one."""
        full, out = dict.fromkeys(self.NAMES, self.BAR), []
        for n, day in enumerate(on or trading_days(10)):
            a, b = (mine if mine is not None and n == 0 else full), (nse if nse is not None else full)
            out.append({"day": day, "asked": len(asked or self.NAMES), "got": len(a), "refused": {}, "against": {"NSE": against(asked or self.NAMES, a, b)}})
        return out

    def test_the_mark(self) -> None:
        self.assertTrue(verdict(self.days())[0])
        self.assertFalse(verdict(self.days(on=trading_days(9)))[0])
        wrong = Bar(100, 110, 90, 109, 1)
        for bad, passed in ((50, True), (51, False)):  # 50 of 5,000 closes are exactly the 1% that is allowed
            self.assertEqual(verdict(self.days({s: wrong if n < bad else self.BAR for n, s in enumerate(self.NAMES)}))[0], passed)
        self.assertFalse(verdict([d | {"against": {"Yahoo": d["against"]["NSE"]}} for d in self.days()])[0])  # Yahoo proves nothing
        self.assertFalse(verdict([])[0])

    def test_wrong_opens_highs_and_lows_fail_even_if_every_close_is_right(self) -> None:
        for bar in (Bar(95, 110, 90, 105, 1), Bar(100, 115, 90, 105, 1), Bar(100, 110, 85, 105, 1)):
            self.assertFalse(verdict(self.days(dict.fromkeys(self.NAMES, bar)))[0])

    def test_a_few_matching_prices_are_no_proof(self) -> None:
        for have, passed in ((0, False), (1, False), (474, False), (475, True)):  # 95% of 500
            days = self.days({s: self.BAR for s in self.NAMES[:have]}, {s: self.BAR for s in self.NAMES[:have]})
            self.assertEqual(unusable(days[0]) is None, passed, have)
            if have < 474:
                self.assertEqual(verdict(days), (False, "Not ready: 0 of 10 sessions could be fully compared with NSE's official prices"))
                self.assertIn("Doesn't count: NSE's file has only", report(days))
        small = self.days(asked=self.NAMES[:399])
        self.assertIn("are needed", unusable(small[0]))
        self.assertFalse(verdict(small)[0])

    def test_empty_comparisons_are_no_error(self) -> None:
        nothing = [{"day": d, "asked": 0, "got": 0, "refused": {}, "against": {"NSE": against([], {}, {})}} for d in trading_days(10)]
        self.assertFalse(verdict(nothing)[0])
        for days in (nothing, self.days({}, {}), [d | {"against": {}} for d in nothing]):
            self.assertIn("Not ready", report(days))

    def test_a_price_for_a_share_that_did_not_trade_counts_as_wrong(self) -> None:
        days = self.days(nse={s: self.BAR for s in self.NAMES[20:]})
        self.assertIsNone(unusable(days[0]))
        self.assertFalse(verdict(days)[0])
        self.assertIn("S7: NSE has no price, perhaps suspended or renamed", report(days))

    def test_shares_that_neither_has_are_named(self) -> None:
        some = {s: self.BAR for s in self.NAMES[1:]}
        days = self.days(some, some)
        days[0]["refused"] = {"S0": "no trade that day"}
        self.assertIn("S0: no price at either (no trade that day)", report(days))

    def test_sessions_far_apart_do_not_count_together(self) -> None:
        days = trading_days(20)
        self.assertTrue(verdict(self.days(on=days[:5] + days[7:12]))[0])
        self.assertFalse(verdict(self.days(on=days[:5] + days[8:13]))[0])
        self.assertTrue(verdict(self.days(on=days[:1] + days[10:20]))[0])  # an old gap is forgotten, its prices still count
        self.assertIn(f"Evenings without a reading: 2 ({days[5]}, {days[6]})", report(self.days(on=days[:5] + days[7:12])))

    def test_every_difference_is_listed(self) -> None:
        odd = Bar(103, 110, 90, 107, 1)
        mine = {s: odd if n < 300 else self.BAR for n, s in enumerate(self.NAMES) if n < 450}
        text = report(self.days(mine, on=trading_days(1)))
        self.assertEqual(sum(f"    S{n}: open +3.00%, close +1.90% (unexplained)" in text for n in range(300)), 300)
        self.assertEqual(sum(f"    S{n}: no Upstox price" in text for n in range(450, 500)), 50)

    def test_a_split_shows_as_one(self) -> None:
        days = self.days({s: Bar(50, 55, 45, 52.5, 1) if s == "S0" else self.BAR for s in self.NAMES})
        self.assertIn("S0: open -50.00%, high -50.00%, low -50.00%, close -50.00% (all prices differ by one ratio, as after a split)", report(days))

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

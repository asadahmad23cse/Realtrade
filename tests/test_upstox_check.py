"""The Upstox check, against invented answers. Nothing here uses the network."""

import io
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pandas as pd

from research import upstox_check as check
from src.experiment.corporate_actions import Action
from src.experiment.nse_calendar import CALENDAR
from src.experiment.upstox_prices import INSTRUMENTS
from src.risk.india_charges import IST

NOW = datetime(2027, 2, 10, 8, tzinfo=IST)
SPLIT = date(2024, 10, 28)


class FakeApi:
    def __init__(self, raw: bool = True, lose_day: str | None = None, minutes: int = 375):
        self.raw, self.lose_day, self.count = raw, lose_day, minutes

    def instruments(self):
        return {"AAA": "NSE_EQ|INE1", "BBB": "NSE_EQ|INE2"}

    def candles(self, key, start, end):
        days = [d for d in pd.bdate_range(start, end) if not CALENDAR.covers(d.date()) or CALENDAR.is_session(d.date())]
        days = pd.DatetimeIndex([d for d in days if str(d.date()) != self.lose_day])
        price = pd.Series(100.0, index=days)
        if self.raw:
            price[price.index >= pd.Timestamp(SPLIT)] = 50.0
        return pd.DataFrame({"open": price, "close": price, "volume": 1.0})

    def minutes(self, key, day):
        times = pd.date_range(f"{day} 09:15", periods=self.count, freq="1min", tz=IST)
        wobble = (50.0 if self.raw else 100.0) * (1 + 1e-6 * (pd.Series(range(self.count), index=times) % 2))
        return pd.DataFrame({"open": wobble, "close": wobble, "volume": 1.0})

    def actions(self, key):
        return [Action(SPLIT, "shares", 2.0, "Bonus 1:1"), Action(date(2025, 8, 14), "dividend", 5.0)]


def answers(url: str) -> dict:
    if "holidays" in url:
        return {"data": [{"date": d, "holiday_type": "TRADING_HOLIDAY", "closed_exchanges": ["NSE"]} for d in CALENDAR.years["2027"]["closed"]]}
    return {"data": {"NSE_EQ|INE1": [{"published_time": 1776251261821}]}}


DAYS = pd.DatetimeIndex([d for d in pd.bdate_range("2026-01-01", "2027-02-09") if not CALENDAR.covers(d.date()) or CALENDAR.is_session(d.date())])


def saved(symbols, today, dividends=((date(2026, 6, 15), 8.0), (date(2026, 9, 15), 4.0)), split=date(2026, 11, 16)):
    """NSE's unadjusted closes for one share, AAA, near 200 rupees, with two dividends and then a 1:1 bonus."""
    rows = [{"symbol": "AAA", "ex_date": pd.Timestamp(d), "purpose": "DIV", "dividend": a, "factor": 1.0, "unclear": 0.0, "scheme": 0.0} for d, a in dividends]
    rows.append({"symbol": "AAA", "ex_date": pd.Timestamp(split), "purpose": "BONUS 1:1", "dividend": 0.0, "factor": 0.5, "unclear": 0.0, "scheme": 0.0})
    price = pd.Series([200 + 7 * ((n * 37) % 11 - 5) / 5 for n in range(len(DAYS))], index=DAYS)
    price[DAYS >= pd.Timestamp(split)] /= 2
    return pd.DataFrame({"AAA": price.round(2)}), pd.DataFrame(rows)


def feed(closes, official, treatment: str) -> pd.Series:
    """The same prices as a broker might return them."""
    out = closes["AAA"].copy()
    for row in official.sort_values("ex_date", ascending=False).itertuples():
        older = out.index < row.ex_date
        if treatment != "raw":
            out[older] *= row.factor
        if treatment == "subtracted":
            out[older] -= row.dividend * (0.5 if row.ex_date < pd.Timestamp("2026-11-16") else 1)
        if treatment == "scaled" and row.dividend:
            out[older] *= 1 - row.dividend / closes["AAA"][older].iloc[-1]
        if treatment == "halved":
            out[older] -= row.dividend / 4
    return out.round(2)


class DividendTests(unittest.TestCase):
    def outcome(self, treatment, **options):
        closes, official = saved(None, None, **options)
        api = MagicMock()
        api.candles.return_value = pd.DataFrame({"close": feed(closes, official, treatment)})
        return check.check_dividends(api, {"AAA": "k"}, closes, official)

    def test_dividends_left_in_older_prices_pass(self) -> None:
        for treatment in ("raw", "split only"):
            status, detail = self.outcome(treatment)
            self.assertEqual(status, "pass", detail)
            self.assertIn("2 kept, 0 removed", detail)

    def test_dividends_taken_out_of_older_prices_fail(self) -> None:
        for treatment in ("subtracted", "scaled"):
            status, detail = self.outcome(treatment)
            self.assertEqual(status, "fail", detail)
            self.assertIn("counted twice", detail)
            self.assertIn("AAA 2026-09-15", detail)
        self.assertEqual(self.outcome("halved")[0], "review")

    def test_what_cannot_be_judged_is_never_a_pass(self) -> None:
        for dividends in (((date(2026, 6, 15), 0.2),), ((date(2027, 2, 9), 8.0),), ((date(2026, 11, 13), 8.0),), ((date(2026, 6, 15), 8.0), (date(2026, 6, 17), 4.0))):
            status, detail = self.outcome("raw", dividends=dividends)
            self.assertEqual(status, "review", detail)

    def test_dividend_handling_never_shows_prices(self) -> None:
        for treatment in ("raw", "subtracted", "halved"):
            self.assertNotRegex(self.outcome(treatment)[1], r"\d\.\d")

    def test_upstox_dividends_are_compared_with_nse(self) -> None:
        official = saved(None, None)[1]
        first, second = Action(date(2026, 6, 15), "dividend", 8.0), Action(date(2026, 9, 15), "dividend", 4.0)
        newest = date(2027, 2, 9)
        for found, expected in (([first, second], "pass"), ([first], "fail"), ([], "fail"), ([first, Action(date(2026, 9, 15), "dividend", 3.0)], "review"),
                                ([first, second, Action(date(2026, 12, 1), "dividend", 1.0)], "review"), ([second], "pass"),
                                ([first, Action(date(2026, 9, 15), "dividend", 1.5), Action(date(2026, 9, 15), "dividend", 2.5)], "pass")):
            self.assertEqual(check.check_dividend_records({"AAA": found}, official, newest)[0], expected, found)
        cut_off = official.assign(dividend=[8.0, 0.0, 0.0])
        status, detail = check.check_dividend_records({"AAA": [first, second]}, cut_off, newest)
        self.assertEqual(status, "review")
        self.assertIn("no amount", detail)

    def test_without_saved_files_a_person_is_told(self) -> None:
        found = check.run(FakeApi(), answers, ["AAA"], NOW, nse=MagicMock(side_effect=FileNotFoundError))
        self.assertEqual({found[n]["status"] for n in ("dividend records", "dividend handling")}, {"review"})
        self.assertIn("Don't register", found["dividend handling"]["detail"])

    def test_error_messages_from_elsewhere_are_not_shown(self) -> None:
        api = FakeApi()
        api.minutes = MagicMock(side_effect=ValueError("could not convert 2470.55"))
        self.assertNotIn("2470", check.run(api, answers, ["AAA"], NOW, nse=saved)["minute candles"]["detail"])


class DividendFeed(FakeApi):
    """Good answers for every check, dividends included."""
    def candles(self, key, start, end):
        closes, official = saved(None, None)
        if start == closes.index.min().date():
            return pd.DataFrame({"close": feed(closes, official, "raw")})
        return super().candles(key, start, end)

    def actions(self, key):
        return super().actions(key)[:1] + [Action(date(2026, 6, 15), "dividend", 8.0), Action(date(2026, 9, 15), "dividend", 4.0)]


class CheckTests(unittest.TestCase):
    def setUp(self) -> None:
        swap = patch.object(check, "DIVIDEND_SAMPLE", ["AAA"])
        swap.start()
        self.addCleanup(swap.stop)

    def statuses(self, api, get=answers) -> dict:
        return {name: row["status"] for name, row in check.run(api, get, ["AAA", "BBB"], NOW, nse=saved).items()}

    def test_good_answers_pass_and_every_planned_check_runs(self) -> None:
        for raw in (True, False):
            found = self.statuses(DividendFeed(raw))
            self.assertEqual(list(found), [name for name, _ in check.PLAN])
            self.assertEqual(found.pop("publication times"), "manual")
            self.assertEqual(set(found.values()), {"pass"})
        detail = check.run(FakeApi(True), answers, ["AAA"], NOW, nse=saved)["split handling"]["detail"]
        self.assertIn("raw", detail)

    def test_bad_answers_are_reported_and_the_rest_still_run(self) -> None:
        self.assertEqual(self.statuses(FakeApi(lose_day="2027-02-09"))["daily candles"], "fail")
        self.assertEqual(self.statuses(FakeApi(lose_day="2027-01-20"))["daily candles"], "fail")
        found = self.statuses(FakeApi(minutes=285))
        self.assertEqual((found["minute candles"], found["holidays"]), ("fail", "pass"))
        self.assertEqual(self.statuses(FakeApi(minutes=200))["index minutes"], "fail")
        self.assertEqual(self.statuses(FakeApi(), lambda url: {"data": []})["holidays"], "review")
        self.assertEqual(self.statuses(FakeApi(), lambda url: {})["holidays"], "fail")
        self.assertEqual(check.run(FakeApi(), answers, ["NOPE"], NOW, nse=saved)["shares"]["status"], "fail")

    def test_a_run_at_another_time_needs_a_repeat(self) -> None:
        for now, expected in ((NOW, "pass"), (NOW.replace(hour=9, minute=10), "pass"), (NOW.replace(hour=20), "review"), (datetime(2027, 2, 13, 8, 30, tzinfo=IST), "review")):
            self.assertEqual(check.check_time(now)[0], expected, now)

    def test_one_late_share_is_named(self) -> None:
        class OneLate(FakeApi):
            def candles(self, key, start, end):
                found = super().candles(key, start, end)
                return found.iloc[:-1] if key.endswith("INE2") and len(found) > 200 else found
        row = check.run(OneLate(), answers, ["AAA", "BBB"], NOW, nse=saved)["daily candles"]
        self.assertEqual(row["status"], "fail")
        self.assertRegex(row["detail"], "BBB|INE2|2027-02-09")

    def test_refused_token_stops_everything(self) -> None:
        api = FakeApi()
        api.candles = MagicMock(side_effect=PermissionError("refused"))
        self.assertRaises(PermissionError, check.run, api, answers, ["AAA"], NOW, saved)

    def test_only_data_addresses_can_be_read(self) -> None:
        inner = MagicMock()
        session = check.ReadOnlySession(inner)
        for url in ("https://api.upstox.com/v2/order/place", "https://api.upstox.com/v2/user/get-funds-and-margin", "https://evil.test/v2/news",
                    "http://api.upstox.com/v2/news", "https://api.upstox.com.evil.test/v2/news"):
            self.assertRaises(PermissionError, session.get, url)
        inner.get.assert_not_called()
        session.get(INSTRUMENTS)
        session.get("https://api.upstox.com/v2/news?category=x")
        self.assertEqual(inner.get.call_count, 2)
        self.assertFalse(hasattr(session, "post"))

    def test_without_connect_nothing_is_contacted_or_read(self) -> None:
        with patch.object(check, "Upstox") as api, patch.object(check, "ReadOnlySession") as session, \
                patch("dotenv.load_dotenv") as env, patch("sys.argv", ["upstox_check.py"]), redirect_stdout(io.StringIO()) as out:
            check.main()
        for used in (api, session, env):
            used.assert_not_called()
        self.assertIn("Nothing was contacted", out.getvalue())


if __name__ == "__main__":
    unittest.main()

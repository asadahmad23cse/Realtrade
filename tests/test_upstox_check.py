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


class CheckTests(unittest.TestCase):
    def statuses(self, api, get=answers) -> dict:
        return {name: row["status"] for name, row in check.run(api, get, ["AAA", "BBB"], NOW).items()}

    def test_good_answers_pass_and_every_planned_check_runs(self) -> None:
        for raw in (True, False):
            found = self.statuses(FakeApi(raw))
            self.assertEqual(list(found), [name for name, _ in check.PLAN])
            self.assertEqual(found.pop("publication times"), "manual")
            self.assertEqual(set(found.values()), {"pass"})
        detail = check.run(FakeApi(True), answers, ["AAA"], NOW)["split handling"]["detail"]
        self.assertIn("raw", detail)

    def test_bad_answers_are_reported_and_the_rest_still_run(self) -> None:
        self.assertEqual(self.statuses(FakeApi(lose_day="2027-02-09"))["daily candles"], "fail")
        self.assertEqual(self.statuses(FakeApi(lose_day="2027-01-20"))["daily candles"], "fail")
        found = self.statuses(FakeApi(minutes=285))
        self.assertEqual((found["minute candles"], found["holidays"]), ("fail", "pass"))
        self.assertEqual(self.statuses(FakeApi(minutes=200))["index minutes"], "fail")
        self.assertEqual(self.statuses(FakeApi(), lambda url: {"data": []})["holidays"], "review")
        self.assertEqual(self.statuses(FakeApi(), lambda url: {})["holidays"], "fail")
        self.assertEqual(check.run(FakeApi(), answers, ["NOPE"], NOW)["shares"]["status"], "fail")

    def test_a_run_at_another_time_needs_a_repeat(self) -> None:
        for now, expected in ((NOW, "pass"), (NOW.replace(hour=9, minute=10), "pass"), (NOW.replace(hour=20), "review"), (datetime(2027, 2, 13, 8, 30, tzinfo=IST), "review")):
            self.assertEqual(check.check_time(now)[0], expected, now)

    def test_one_late_share_is_named(self) -> None:
        class OneLate(FakeApi):
            def candles(self, key, start, end):
                found = super().candles(key, start, end)
                return found.iloc[:-1] if key.endswith("INE2") and len(found) > 200 else found
        row = check.run(OneLate(), answers, ["AAA", "BBB"], NOW)["daily candles"]
        self.assertEqual(row["status"], "fail")
        self.assertRegex(row["detail"], "BBB|INE2|2027-02-09")

    def test_refused_token_stops_everything(self) -> None:
        api = FakeApi()
        api.candles = MagicMock(side_effect=PermissionError("refused"))
        self.assertRaises(PermissionError, check.run, api, answers, ["AAA"], NOW)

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

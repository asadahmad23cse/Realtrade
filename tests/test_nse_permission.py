"""No NSE download may start without permission on record; files on disk stay readable."""

import gzip
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from research import build_data
from src.data import nse_actions, nse_history
from src.data.nse_history import PERMISSION_VARIABLE, NsePermissionError

DAY = date(2026, 1, 5)


class NsePermissionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(PERMISSION_VARIABLE, None)

    def test_every_download_stops_before_the_network(self) -> None:
        session = MagicMock()
        with patch("requests.Session", return_value=session):
            for blank in (None, "  "):
                if blank:
                    os.environ[PERMISSION_VARIABLE] = blank
                for call in (
                    lambda: nse_history.fetch_day(DAY, session),
                    lambda: nse_history.download_year(2026, self.cache),
                    lambda: nse_actions._issue(DAY, session),
                    lambda: nse_actions.download_year(2026, self.cache),
                ):
                    self.assertRaises(NsePermissionError, call)
        session.get.assert_not_called()

    def test_recorded_permission_allows_a_request(self) -> None:
        os.environ[PERMISSION_VARIABLE] = "letter-123"
        session = MagicMock()
        session.get.return_value.status_code = 404
        self.assertIsNone(nse_history.fetch_day(DAY, session))
        session.get.assert_called_once()

    def test_files_on_disk_are_still_used(self) -> None:
        with gzip.open(self.cache / "2026.csv.gz", "wt") as handle:
            handle.write("date,symbol\n2026-01-05,TEST\n")
        self.assertTrue(nse_history.download_year(2026, self.cache).exists())
        self.assertEqual(nse_history.load([2026], self.cache)["symbol"].tolist(), ["TEST"])
        with patch.object(nse_history, "CACHE", self.cache), patch.object(nse_actions, "CACHE", self.cache):
            self.assertEqual(build_data.available_years(), [2026])

    def test_building_with_no_files_is_an_error(self) -> None:
        with patch.object(nse_history, "CACHE", self.cache), patch.object(nse_actions, "CACHE", self.cache):
            self.assertRaises(NsePermissionError, build_data.available_years)


if __name__ == "__main__":
    unittest.main()

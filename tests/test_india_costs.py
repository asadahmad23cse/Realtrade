"""Indian charges, checked against figures worked out by hand from Zerodha's published rates."""

import unittest
from datetime import date

from src.risk.cost_model import CostModel
from src.risk.india_charges import delivery_charges

DAY = date(2027, 1, 4)


class ChargeTests(unittest.TestCase):
    def test_buying_one_lakh(self) -> None:
        # STT 100 + exchange 3.07 + SEBI 0.10 + stamp 15 + GST 18% of 3.17
        charges = delivery_charges("BUY", 100_000, DAY)
        self.assertAlmostEqual(charges.total, 118.74, places=2)
        self.assertAlmostEqual(charges.stamp, 15.0)
        self.assertEqual(charges.demat_fee, 0)

    def test_selling_one_lakh(self) -> None:
        charges = delivery_charges("SELL", 100_000, DAY, demat_fee=True)
        self.assertAlmostEqual(charges.total, 119.08, places=2)
        self.assertEqual(charges.stamp, 0)

    def test_unknown_date_or_side_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            delivery_charges("BUY", 1_000, date(2020, 1, 1))
        with self.assertRaises(ValueError):
            delivery_charges("HOLD", 1_000, DAY)

    def test_cost_model_adds_charges_to_indian_stocks_only(self) -> None:
        # No volatility, trending market: slippage 0.03% + half spread 0.02% + charges 0.1112%
        self.assertAlmostEqual(CostModel().estimate("indian_stock", 2.0, 0.0, regime="BULL"), 0.16124, places=5)
        self.assertAlmostEqual(CostModel().estimate("us_stock", 2.0, 0.0, regime="BULL"), 0.02, places=5)


if __name__ == "__main__":
    unittest.main()

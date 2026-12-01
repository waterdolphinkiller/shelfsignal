"""The margin floor price must never round down below the minimum margin it promises."""

import unittest

from shelfsignal.strategy.margin import compute_margin_floor_price, compute_net_profit_and_margin


class TestFloorPriceRounding(unittest.TestCase):
    def test_selling_at_the_floor_keeps_the_minimum_margin(self) -> None:
        # (cogs, platform_fee_pct, fulfillment_cost, min_margin_pct)
        cases = [
            (10.0, 15.0, 0.0, 30.0),  # exact floor 18.1818... used to round down to 18.18 -> 29.99%
            (7.33, 12.0, 2.1, 25.0),
            (21.0, 3.0, 4.5, 20.0),
            (3.0, 30.0, 1.0, 10.0),
        ]
        for cogs, fee, fulfil, min_margin in cases:
            with self.subTest(cogs=cogs, fee=fee, fulfil=fulfil, min_margin=min_margin):
                floor = compute_margin_floor_price(cogs, fee, fulfil, min_margin)
                _, margin = compute_net_profit_and_margin(floor, cogs, fee, fulfil)
                self.assertGreaterEqual(margin, min_margin, f"floor {floor} gives {margin}% margin")

    def test_floor_is_rounded_up_to_the_cent(self) -> None:
        self.assertEqual(compute_margin_floor_price(10.0, 15.0, 0.0, 30.0), 18.19)
        self.assertEqual(compute_margin_floor_price(21.0, 3.0, 4.5, 20.0), 33.12)

    def test_exact_cent_floors_are_not_bumped_up(self) -> None:
        # (11 + 0) / (1 - 0.30 - 0.15) = 20.00 exactly; float noise must not turn it into 20.01
        self.assertEqual(compute_margin_floor_price(11.0, 30.0, 0.0, 15.0), 20.0)


if __name__ == "__main__":
    unittest.main()

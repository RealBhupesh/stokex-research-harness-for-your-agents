import unittest

from stockex.backtest.engine import _risk_adjusted
from stockex.market.costs import INTRADAY, cost_report, itemise, proportional_bps
from stockex.signals.risk_plan import DEFAULT_RISK_PARAMS


class ChargeTests(unittest.TestCase):
    def test_delivery_round_trip_matches_a_hand_calculation(self):
        # Buy 1,00,000 and sell 1,10,000 on NSE.
        items = itemise(100_000, 110_000)["items"]
        self.assertAlmostEqual(items["stt"], 210.0)
        self.assertAlmostEqual(items["stamp_duty"], 15.0)
        self.assertAlmostEqual(items["exchange_transaction"], 6.447)
        self.assertAlmostEqual(items["sebi"], 0.21)
        self.assertAlmostEqual(items["gst"], 0.18 * (6.447 + 0.21), places=4)
        self.assertAlmostEqual(items["dp_charge"], 15.34)
        self.assertEqual(items["brokerage"], 0)
        self.assertAlmostEqual(itemise(100_000, 110_000)["net_pnl"], 10_000 - sum(items.values()), places=3)

    def test_intraday_brokerage_is_capped_per_order(self):
        self.assertAlmostEqual(itemise(10_000, 10_000, schedule=INTRADAY)["items"]["brokerage"], 6.0)
        self.assertAlmostEqual(itemise(1e6, 1e6, schedule=INTRADAY)["items"]["brokerage"], 40.0)
        self.assertAlmostEqual(itemise(1e6, 1e6, schedule=INTRADAY)["items"]["stt"], 250.0)

    def test_break_even_exit_clears_every_charge(self):
        report = cost_report(500, 40, spread_bps=10, sell_days=2)
        exit_price = report["break_even_exit"]
        self.assertAlmostEqual(cost_report(500, 40, exit_price=exit_price, spread_bps=10, sell_days=2)["net_pnl"],
                               0, delta=0.05)

    def test_default_estimate_covers_the_statutory_charges(self):
        self.assertGreater(DEFAULT_RISK_PARAMS["round_trip_cost_bps"], proportional_bps())
        self.assertAlmostEqual(proportional_bps(), 22.248, places=3)
        self.assertGreater(proportional_bps(exchange="BSE"), proportional_bps())

    def test_bad_inputs_are_rejected(self):
        for price, shares, kwargs in ((0, 1, {}), (float("nan"), 1, {}), (10, 0, {}), (10, True, {}), (10, 1.5, {}),
                                      (10, 1, {"product": "options"}), (10, 1, {"exchange": "MCX"}),
                                      (10, 1, {"sell_days": -1}), (10, 1, {"spread_bps": -1}), (True, 1, {})):
            with self.subTest(price=price, shares=shares, **kwargs), self.assertRaises(ValueError):
                cost_report(price, shares, **kwargs)


class RiskAdjustedTests(unittest.TestCase):
    def test_short_or_flat_curves_do_not_invent_ratios(self):
        self.assertIsNone(_risk_adjusted([100] * 10, 0.0)["sharpe"])
        self.assertIsNone(_risk_adjusted([100] * 40, 0.0)["sharpe"])
        self.assertIsNone(_risk_adjusted([100] * 40, 0.0)["calmar"])

    def test_known_curve(self):
        equity = [100.0]
        for i in range(250):
            equity.append(equity[-1] * (1.01 if i % 2 else 0.995))
        result = _risk_adjusted(equity, -0.005)
        mean, deviation = 0.0025, 0.0075 * (250 / 249) ** 0.5
        self.assertAlmostEqual(result["sharpe"], mean / deviation * 250 ** 0.5, places=3)
        self.assertAlmostEqual(result["sortino"], mean / (0.005 / 2 ** 0.5) * 250 ** 0.5, places=3)
        self.assertAlmostEqual(result["cagr"], equity[-1] / 100 - 1, places=5)
        self.assertAlmostEqual(result["calmar"], result["cagr"] / 0.005, places=1)


if __name__ == "__main__":
    unittest.main()

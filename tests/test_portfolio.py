import math
import pathlib
import random
import tempfile
import unittest
from datetime import date

import market_fixtures as fx
from stockex.market.importers import import_market_batch
from stockex.market.schema import open_market_db
from stockex.portfolio import Holding, PortfolioBudget, load_holdings, portfolio_risk, validate_limits
from stockex.portfolio.risk import _tail, correlation


class HoldingsFileTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as root:
            path = pathlib.Path(root) / "h.csv"
            path.write_text(text, encoding="utf-8")
            return load_holdings(path)

    def test_plain_and_broker_style_files(self):
        plain = self.load("symbol,quantity,average_price,stop\nINFY,10,1500.5,1400\nTCS,5,3000,\n")
        self.assertEqual(plain, [Holding("INFY", 10, 1500.5, 1400.0), Holding("TCS", 5, 3000.0)])
        kite = self.load('Instrument,Qty.,Avg. cost,LTP\nM&M,"1,000","2,500.00",2600\nBAJAJ-AUTO,2,9000,9100\n')
        self.assertEqual([(h.symbol, h.quantity) for h in kite], [("M&M", 1000), ("BAJAJ-AUTO", 2)])
        titled = self.load("Equity holdings\n\nSymbol,Quantity Available,Average Price\nSBIN-EQ,7,800\n")
        self.assertEqual(titled, [Holding("SBIN", 7, 800.0)])

    def test_malformed_files_are_rejected_whole(self):
        head = "symbol,quantity,average_price\n"
        for body in ("INFY,-1,10\n", "INFY,1.5,10\n", "INFY,nan,10\n", "INFY,1,inf\n", "INFY,,10\n", "INFY,1,10\nINFY,1,10\n",
                     "=HYPERLINK(1),1,10\n", "INFY;DROP TABLE,1,10\n", ",1,10\n"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.load(head + body)
        for text in ("", "a,b\n1,2\n", "symbol,quantity\nINFY,1\n", "symbol,qty,quantity,average_price\nINFY,1,1,1\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.load(text)


class RiskMathTests(unittest.TestCase):
    def test_tail_uses_the_worst_observations(self):
        losses = [i / 1000 for i in range(-50, 50)]
        var, shortfall = _tail(losses, 0.95)
        self.assertAlmostEqual(var, 0.045)
        self.assertAlmostEqual(shortfall, (0.045 + 0.046 + 0.047 + 0.048 + 0.049) / 5)
        self.assertEqual(_tail([-0.01] * 100, 0.95), (0.0, 0.0))

    def test_correlation_needs_overlap_and_variation(self):
        rng = random.Random(1)
        a = {f"d{i:03d}": rng.gauss(0, 1) for i in range(60)}
        self.assertAlmostEqual(correlation(a, {k: 2 * v + 1 for k, v in a.items()}), 1.0)
        self.assertAlmostEqual(correlation(a, {k: -v for k, v in a.items()}), -1.0)
        self.assertIsNone(correlation(a, dict(list(a.items())[:39])))
        self.assertIsNone(correlation(a, dict.fromkeys(a, 0.0)))


class BookTests(unittest.TestCase):
    """A leveraged clone of the index has known beta, VaR and stress losses."""

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        root = pathlib.Path(directory.name)
        cls.db = open_market_db(root / "m.sqlite3")
        cls.addClassCleanup(cls.db.close)
        rng, index, twice, files = random.Random(3), 20000.0, 100.0, []
        cls.moves = []
        days = fx.weekdays(date(2025, 6, 2), 120)
        for n, day in enumerate(days):
            move = rng.gauss(0, 0.01) if n else 0.0
            cls.moves.append(move)
            previous, index, twice = twice, index * (1 + move), twice * (1 + 2 * move)
            cm, ix = root / f"sec_bhavdata_full_{day:%d%m%Y}.csv", root / f"ind_close_all_{day:%d%m%Y}.csv"
            fx.write_cm_full(cm, [fx.cm_full_line("TWICE", day, twice, twice, twice, twice, previous, 1_000_000, 40)])
            fx.write_index(ix, [fx.index_line("Nifty 50", day, index, index, index, index)])
            files += [cm, ix]
        import_market_batch(cls.db, files)
        cls.day = days[-1].isoformat()
        cls.price = cls.db.execute("SELECT close FROM bars ORDER BY trade_date DESC LIMIT 1").fetchone()[0]

    def test_known_book(self):
        stop = round(self.price * 0.9, 2)
        report = portfolio_risk(self.db, [Holding("TWICE", 1000, 90.0, stop)], self.day, cash=1000 * self.price)
        position = report["positions"][0]
        self.assertAlmostEqual(position["beta"], 2.0, places=1)
        self.assertAlmostEqual(position["weight"], 0.5)
        self.assertAlmostEqual(report["open_risk"], 1000 * (self.price - stop), places=1)
        # Half the equity in a 2x clone: a 10% index fall costs 10% of equity.
        self.assertAlmostEqual(report["stress"][1]["loss_pct"], 0.10, places=2)
        self.assertAlmostEqual(report["tail"]["worst_day"]["return"], min(self.moves), places=3)
        ordered = sorted(-m for m in self.moves[1:])
        self.assertAlmostEqual(report["tail"]["var_95_1d"], ordered[-math.ceil(119 * 0.05)], places=3)
        self.assertEqual({i["code"] for i in report["issues"]},
                         {"POSITION_TOO_LARGE", "SECTOR_UNKNOWN"})
        self.assertAlmostEqual(position["days_to_exit"], 1000 / (1_000_000 * 0.1), delta=0.01)

    def test_unpriced_or_unstopped_holdings_are_reported(self):
        blocked = portfolio_risk(self.db, [Holding("GONE", 1, 1.0)], self.day)
        self.assertEqual(blocked["status"], "BLOCKED")
        report = portfolio_risk(self.db, [Holding("TWICE", 1, 1.0)], self.day)
        self.assertEqual((report["positions"][0]["stop_basis"], report["positions"][0]["action"]),
                         ("ASSUMED_3_ATR", "SET_STOP"))
        self.assertGreater(report["open_risk"], 0)
        breached = portfolio_risk(self.db, [Holding("TWICE", 1, 1.0, stop=self.price * 2)], self.day)
        self.assertEqual(breached["positions"][0]["action"], "EXIT_STOP_BREACHED")
        # A stop already passed must not free the risk budget.
        self.assertGreater(breached["open_risk"], 0)
        self.assertIn("STOP_BREACHED", {i["code"] for i in breached["issues"]})
        self.assertEqual(portfolio_risk(self.db, [], self.day, cash=100)["equity"], 100)


class BudgetTests(unittest.TestCase):
    plan = {"shares": 100, "entry": 100.0, "stop": 95.0, "round_trip_cost_per_share": 0.5}

    def test_each_limit_binds_in_turn(self):
        for kwargs, binding, shares in (
                ({"cash": 1e6}, "planned size", 100), ({"cash": 5_025}, "cash", 50),
                ({"cash": 1e6, "open_risk": 59_670}, "open-risk limit", 60)):
            result = PortfolioBudget(equity=1e6, **kwargs).approve("A", None, self.plan)
            self.assertEqual((result["binding"], result["shares"]), (binding, shares))
        sector = PortfolioBudget(equity=1e6, cash=1e6, sector_values={"IT": 343_000}).approve("A", "IT", self.plan)
        self.assertEqual((sector["binding"], sector["shares"]), ("sector limit", 70))

    def test_a_shrunk_order_is_repriced_and_can_be_vetoed(self):
        budget = PortfolioBudget(equity=1e6, cash=5_025)
        cost_at = lambda shares: 0.4 + 10 / shares
        self.assertIn("too dear", budget.approve("A", "IT", self.plan, cost_at=cost_at,
                                                 veto=lambda shares, cost: "too dear")["reason"])
        result = budget.approve("A", "IT", self.plan, cost_at=cost_at)
        self.assertLessEqual(result["shares"] * (100 + cost_at(result["shares"])), 5_025)
        self.assertAlmostEqual(result["planned_loss"], result["shares"] * (5 + cost_at(result["shares"])), places=2)

    def test_refusals_leave_the_budget_unchanged(self):
        budget = PortfolioBudget(equity=1e6, cash=1_000, positions=["HELD"])
        before = budget.snapshot()
        for symbol, plan in (("HELD", self.plan), ("A", self.plan), ("A", {**self.plan, "shares": None}),
                             ("A", {**self.plan, "stop": 101.0})):
            self.assertFalse(budget.approve(symbol, None, plan)["approved"])
        self.assertEqual(budget.snapshot(), before)

    def test_invalid_limits(self):
        for limits in ({"nope": 1}, {"max_open_risk_pct": 0}, {"max_open_risk_pct": 2}, {"max_positions": 1.5},
                       {"max_sector_pct": True}, {"max_sector_pct": float("nan")}):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                validate_limits(limits)


if __name__ == "__main__":
    unittest.main()

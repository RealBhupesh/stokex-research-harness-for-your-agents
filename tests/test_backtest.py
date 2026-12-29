import pathlib
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace
from stockex.backtest.engine import _fill_shares, _portfolio, _stats

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import market_fixtures as fx
from stockex.backtest import build_scorecard, data_fingerprint, run_backtest, simulate_trade
from stockex.market.importers import import_market_file
from stockex.market.queries import trading_dates
from stockex.market.schema import open_market_db
from stockex.signals.scan import _track_record, scan


def file_date(path):
    digits = re.search(r"(\d{8})", path.name)[1]
    if path.name.startswith("BhavCopy"):
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    return f"{digits[4:]}-{digits[2:4]}-{digits[:2]}"


PLAN = {"entry": 100.0, "stop": 95.0, "t1": 107.5, "t2": 115.0, "time_stop_sessions": 5}


def series_after(*bars):
    """Signal bar followed by the given (open, high, low, close) bars."""
    rows = [(99, 99.9, 98, 99.5)] + list(bars)
    return fx.make_series([(o, h, l, c, 1000, 50.0) for o, h, l, c in rows])


class SimulateTradeTests(unittest.TestCase):
    def test_fill_at_trigger_then_t1_and_t2(self):
        trade = simulate_trade(series_after((99.5, 101, 99, 100.5), (101, 108, 100.5, 107), (107, 116, 106, 115)),
                               0, PLAN, cost_bps=0)
        self.assertEqual((trade["fill"], trade["exit_reason"]), (100.0, "T2"))
        self.assertAlmostEqual(trade["r_multiple"], (0.5 * 7.5 + 0.5 * 15) / 5)
        self.assertEqual([leg["reason"] for leg in trade["legs"]], ["T1", "T2"])

    def test_gap_through_trigger_fills_at_open_and_costs_reduce_r(self):
        trade = simulate_trade(series_after((102, 103, 101, 102.5), (102.5, 103, 102, 102.5)), 0,
                               dict(PLAN, time_stop_sessions=2), cost_bps=50)
        self.assertEqual((trade["fill"], trade["exit_reason"]), (102.0, "TIME_STOP"))
        self.assertAlmostEqual(trade["r_multiple"], (0.5 - 102 * 0.005) / 7)

    def test_no_fill_expires(self):
        trade = simulate_trade(series_after((99, 99.8, 98, 99)), 0, PLAN, cost_bps=0)
        self.assertFalse(trade["filled"])

    def test_bar_touching_stop_and_target_counts_as_stop(self):
        trade = simulate_trade(series_after((99.5, 101, 99, 100.5), (100, 116, 94, 110)), 0, PLAN, cost_bps=0)
        self.assertEqual(trade["exit_reason"], "STOP")
        self.assertAlmostEqual(trade["r_multiple"], -1.0)

    def test_gap_below_stop_exits_at_open(self):
        trade = simulate_trade(series_after((99.5, 101, 99, 100.5), (90, 92, 89, 91)), 0, PLAN, cost_bps=0)
        self.assertEqual((trade["exit_reason"], trade["legs"][-1]["price"]), ("GAP_STOP", 90))
        self.assertAlmostEqual(trade["r_multiple"], -2.0)

    def test_after_t1_stop_moves_to_breakeven(self):
        trade = simulate_trade(series_after((99.5, 101, 99, 100.5), (101, 108, 100.5, 107), (106, 106.5, 99, 99.5)),
                               0, PLAN, cost_bps=0)
        self.assertEqual([leg["reason"] for leg in trade["legs"]], ["T1", "TRAIL_STOP"])
        self.assertGreater(trade["r_multiple"], 0)

    def test_locked_upper_circuit_cannot_be_bought(self):
        trade = simulate_trade(series_after((105, 105, 105, 105)), 0, PLAN, cost_bps=0)
        self.assertEqual((trade["filled"], trade["reason"]), (False, "CIRCUIT_LOCKED"))

    def test_locked_lower_circuit_delays_the_stop_exit(self):
        trade = simulate_trade(series_after((99.5, 101, 99, 100.5), (90, 90, 90, 90), (88, 89, 86, 87)), 0,
                               PLAN, cost_bps=0)
        self.assertEqual((trade["exit_reason"], trade["legs"][-1]["price"]), ("GAP_STOP", 88))
        self.assertAlmostEqual(trade["r_multiple"], -2.4)

    def test_plan_cost_overrides_flat_cost(self):
        plan = dict(PLAN, round_trip_cost_per_share=1.0, time_stop_sessions=1)
        trade = simulate_trade(series_after((99.5, 101, 99, 100.5)), 0, plan, cost_bps=0)
        self.assertAlmostEqual(trade["r_multiple"], (0.5 - 1.0) / 5)

    def test_gap_at_or_above_first_target_cancels_entry(self):
        trade = simulate_trade(series_after((120, 121, 119, 120)), 0, PLAN, cost_bps=0)
        self.assertFalse(trade["filled"])
        self.assertEqual(trade["reason"], "GAP_AT_OR_ABOVE_T1")
        at_t1 = simulate_trade(series_after((107.5, 108, 107, 108)), 0, PLAN, cost_bps=0)
        self.assertFalse(at_t1["filled"])


class PortfolioAccountingTests(unittest.TestCase):
    def simulate(self, days, close, trade, candidates=None):
        series = SimpleNamespace(dates=days, close=close)
        universe = SimpleNamespace(features={"X": SimpleNamespace(series=series)})
        candidate = {"symbol": "X", "plan": {"shares": 10}}
        daily = {day: ("NEUTRAL", [candidate] if day == days[0] else []) for day in days}
        return _portfolio(universe.features, days, daily, [trade], 1000, 5, {})

    def test_gap_size_preserves_frozen_loss_budget_including_costs(self):
        plan = dict(PLAN, shares=100, round_trip_cost_per_share=1,
                    planned_loss=600, position_value=10000)
        trade = {"fill": 105, "round_trip_cost_per_share": 1.05}
        shares = _fill_shares(plan, trade, 100000)
        self.assertEqual(shares, 54)
        self.assertLessEqual(shares * (105 - PLAN["stop"] + 1.05), 600)
        self.assertLessEqual(shares * 105, 10000)
        self.assertEqual(_fill_shares(dict(plan, shares=1, planned_loss=6), trade, 100000), 0)

    def test_gap_size_preserves_exposure_and_available_cash(self):
        plan = dict(PLAN, shares=100, planned_loss=10000, position_value=10000)
        trade = {"fill": 105, "round_trip_cost_per_share": 0}
        self.assertEqual(_fill_shares(plan, trade, 100000), 95)
        self.assertEqual(_fill_shares(plan, trade, 1000), 9)
        self.assertEqual(_fill_shares(plan, trade, 10), 0)

    def test_gap_size_never_increases_original_order_quantity(self):
        plan = dict(PLAN, shares=10, planned_loss=10000, position_value=100000)
        self.assertEqual(_fill_shares(plan, {"fill": 100, "round_trip_cost_per_share": 0}, 100000), 10)

    def test_partial_exit_books_cash_and_marks_only_remaining_shares(self):
        days = ["2026-01-01", "2026-01-02", "2026-01-03"]
        trade = {"symbol": "X", "signal_date": days[0], "entry_date": days[1],
                 "exit_date": "2026-01-04", "fill": 100, "return_pct": .10,
                 "r_multiple": 1, "sessions_held": 3, "exit_reason": "END_OF_DATA",
                 "legs": [{"date": days[1], "fraction": .5, "price": 120, "reason": "T1"},
                          {"date": "2026-01-04", "fraction": .5, "price": 100, "reason": "END_OF_DATA"}]}
        result = self.simulate(days, [100, 120, 100], trade)
        self.assertEqual(result["final_equity"], 1100)
        self.assertAlmostEqual(result["max_drawdown"], -1 / 12, places=5)
        self.assertEqual(result["stats"]["trades"], 0)

    def test_entry_cost_is_not_booked_on_signal_day(self):
        days = ["2026-01-01", "2026-01-02"]
        trade = {"symbol": "X", "signal_date": days[0], "entry_date": days[1],
                 "exit_date": days[1], "fill": 100, "return_pct": -.1,
                 "r_multiple": -1, "sessions_held": 1, "exit_reason": "STOP",
                 "legs": [{"date": days[1], "fraction": 1, "price": 90, "reason": "STOP"}]}
        result = self.simulate(days, [50, 90], trade)
        self.assertEqual([p["equity"] for p in result["equity_curve"]], [1000, 900])

    def test_split_adjusted_marks_preserve_signal_day_share_value(self):
        days = ["2026-01-01", "2026-01-02"]
        trade = {"symbol": "X", "signal_date": days[0], "entry_date": days[1],
                 "exit_date": "2026-01-03", "fill": 100, "price_scale": 2,
                 "return_pct": .1, "r_multiple": 1, "sessions_held": 2,
                 "exit_reason": "END_OF_DATA", "legs": [
                     {"date": "2026-01-03", "fraction": 1, "price": 110, "reason": "END_OF_DATA"}]}
        self.assertEqual(self.simulate(days, [50, 55], trade)["final_equity"], 1100)

    def test_censored_trade_does_not_contribute_a_win(self):
        self.assertEqual(_stats([{"exit_reason": "END_OF_DATA"}])["trades"], 0)


class WalkForwardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.root = root = pathlib.Path(cls.directory.name)
        cls.db = open_market_db(root / "m.sqlite3")
        cls.files = fx.generate_market(root, symbols=25, days=280, fo_symbols=8, seed=11)
        for path in cls.files:
            import_market_file(cls.db, path)
        cls.dates = trading_dates(cls.db, "2000-01-01", "2100-01-01")

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.directory.cleanup()

    def test_backtest_is_deterministic_and_reports_every_setup_in_scorecard(self):
        start, end = self.dates[200], self.dates[-6]
        first = run_backtest(self.db, start, end, max_positions=3)
        second = run_backtest(self.db, start, end, max_positions=3)
        self.assertEqual(first["overall"], second["overall"])
        self.assertEqual(first["portfolio"]["equity_curve"], second["portfolio"]["equity_curve"])
        self.assertGreater(first["overall"]["trades"], 0)
        self.assertTrue(all(t["signal_date"] <= end for t in first["trades"]))
        self.assertLessEqual(first["portfolio"]["trades_taken"], first["overall"]["trades"])
        card = build_scorecard(first, data_fingerprint(self.db, start, end))
        self.assertEqual(len(card["setups"]), 9)
        for entry in card["setups"].values():
            overall = entry["overall"]
            self.assertEqual(entry["status"], "UNPROVEN" if overall["reasons"] else "PROVEN")
            if entry["status"] == "PROVEN":
                self.assertGreater(overall["expectancy_lower_bound"], 0)
                self.assertGreaterEqual(overall["trades"], 30)

    def test_scan_does_not_see_future_bars(self):
        day = self.dates[240]
        truncated = open_market_db(self.root / "truncated.sqlite3")
        try:
            for path in self.files:
                if file_date(path) <= day:
                    import_market_file(truncated, path)
            with_future = scan(self.db, day, risk_params={"capital": 1_000_000})
            without_future = scan(truncated, day, risk_params={"capital": 1_000_000})
        finally:
            truncated.close()
        self.assertEqual(with_future["candidates"], without_future["candidates"])
        self.assertEqual(with_future["regime"], without_future["regime"])

    def test_scan_rejects_in_sample_scorecard(self):
        card = {"period": {"to": self.dates[-1], "data_through": self.dates[-1]}, "setups": {}}
        with self.assertRaisesRegex(ValueError, "overlap"):
            scan(self.db, self.dates[-10], scorecard=card)


class TrackRecordTests(unittest.TestCase):
    def card(self, trades, expectancy, version=1):
        stats = {"trades": trades, "expectancy_r": expectancy, "hit_rate": 0.5,
                 "status": "PROVEN", "expectancy_lower_bound": expectancy - 0.05}
        return {"setups": {"BREAKOUT_52W": {"version": version, "overall": stats, "by_regime": {"RISK_ON": stats}}}}

    def test_status_rules(self):
        self.assertEqual(_track_record(None, "BREAKOUT_52W", "RISK_ON")["status"], "NO_SCORECARD")
        self.assertEqual(_track_record(self.card(40, 0.2), "BREAKOUT_52W", "RISK_ON")["status"], "PROVEN")
        self.assertEqual(_track_record(self.card(10, 0.9), "BREAKOUT_52W", "RISK_ON")["status"], "UNPROVEN")
        self.assertEqual(_track_record(self.card(40, -0.1), "BREAKOUT_52W", "RISK_ON")["status"], "UNPROVEN")
        self.assertEqual(_track_record(self.card(40, 0.2, version=0), "BREAKOUT_52W", "RISK_ON")["status"], "UNPROVEN")
        record = _track_record(self.card(40, 0.2), "BREAKOUT_52W", "RISK_OFF")
        self.assertEqual(record["basis"], "overall")


if __name__ == "__main__":
    unittest.main()

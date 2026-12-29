"""Regression tests for data and simulation faults that would flatter a backtest."""

import contextlib
import copy
import json
import pathlib
import sqlite3
import tempfile
import unittest

import market_fixtures as fx
from stockex.backtest import journal, run_backtest
from stockex.backtest.engine import STOPPED_AFTER_SESSIONS, _stats, simulate_trade
from stockex.market.corporate import adjustment_events, parse_purpose
from stockex.market.importers import MarketImportError, import_market_batch, import_market_file
from stockex.market.queries import announcements_between, sector_map, trading_dates
from stockex.market.schema import initialize_market_schema, open_market_db
from stockex.signals.fo import fo_features
from stockex.signals.scan import _track_record, apply_meta, jev_proof, prepare_universe, evaluate_day
from stockex.signals.setups import SETUP_VERSIONS
from test_jev_model import SequenceClient, proven_scorecard

PLAN = {"entry": 100.0, "stop": 90.0, "t1": 115.0, "t2": 130.0, "time_stop_sessions": 5}
SIGNAL = (99, 99.9, 98, 99.5)


def bars(*rows):
    return fx.make_series([(o, h, l, c, 1000, 50.0) for o, h, l, c in (SIGNAL, *rows)])


def later_sessions(series, count):
    """The stock's own sessions plus ``count`` more on which only the market traded."""
    following = fx.make_series([(1, 1, 1, 1, 1, 1.0)] * (len(series) + count))
    return list(following.dates)


class StoppedTradingTests(unittest.TestCase):
    def crash(self):
        return bars((99.5, 101, 99, 100), (80, 80, 80, 80), (64, 64, 64, 64), (51, 51, 51, 51))

    def test_a_stock_that_stops_trading_is_a_counted_loss(self):
        series = self.crash()
        sessions = later_sessions(series, 10)
        trade = simulate_trade(series, 0, PLAN, cost_bps=0, sessions=sessions)
        self.assertEqual(trade["exit_reason"], "STOPPED_TRADING")
        self.assertAlmostEqual(trade["r_multiple"], -4.9)
        self.assertEqual(_stats([trade])["trades"], 1)
        # Dated when the halt was apparent, so a walk-forward model cannot learn of it early.
        self.assertEqual(trade["exit_date"], sessions[len(series) + STOPPED_AFTER_SESSIONS - 1])

    def test_a_halt_above_the_stop_is_not_assumed_to_be_sellable(self):
        series = bars((99.5, 101, 99, 100), (100, 112, 100, 111))
        trade = simulate_trade(series, 0, PLAN, cost_bps=0, sessions=later_sessions(series, 10))
        self.assertAlmostEqual(trade["r_multiple"], -1.0)

    def test_the_end_of_the_data_still_leaves_a_trade_open(self):
        series = self.crash()
        for missing in (0, STOPPED_AFTER_SESSIONS - 1):
            trade = simulate_trade(series, 0, PLAN, cost_bps=0, sessions=later_sessions(series, missing))
            self.assertEqual(trade["exit_reason"], "END_OF_DATA")

    def test_removing_a_losers_bars_cannot_improve_the_backtest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            with contextlib.closing(open_market_db(root / "m.sqlite3")) as db:
                import_market_batch(db, fx.generate_market(root, symbols=24, days=200, seed=11))
                dates = trading_dates(db, "2000-01-01", "2100-01-01")
                period = (dates[70], dates[150])
                before = run_backtest(db, *period)
                loser = next(t for t in before["trades"] if t["r_multiple"] < 0 and t["sessions_held"] > 1)
                db.execute("DELETE FROM bars WHERE symbol = ? AND trade_date >= ?", (loser["symbol"], loser["exit_date"]))
                for fast in (True, False):
                    after = run_backtest(db, *period, fast=fast)
                    same = next(t for t in after["trades"] if (t["symbol"], t["signal_date"]) ==
                                (loser["symbol"], loser["signal_date"]))
                    self.assertEqual(same["exit_reason"], "STOPPED_TRADING")
                    self.assertLess(same["r_multiple"], 0)
                    self.assertGreaterEqual(after["stopped_trading_trades"], 1)
                    self.assertEqual(after["overall"]["trades"] + after["censored_trades"], len(after["trades"]))


class FillAndExitTests(unittest.TestCase):
    def test_an_order_expires_after_one_market_session(self):
        series = bars((99.5, 116, 99, 115))
        gap = copy.deepcopy(series)
        gap.dates[1] = "2025-04-07"
        sessions = [series.dates[0], series.dates[1], "2025-04-07"]
        self.assertEqual(simulate_trade(gap, 0, PLAN, cost_bps=0, sessions=sessions),
                         {"filled": False, "signal_date": series.dates[0], "reason": "NO_BAR_NEXT_SESSION"})
        self.assertIsNone(simulate_trade(gap.truncated(1), 0, PLAN, cost_bps=0, sessions=sessions[:1]))
        self.assertTrue(simulate_trade(series, 0, PLAN, cost_bps=0, sessions=list(series.dates))["filled"])

    def test_a_time_stop_waits_for_a_session_that_can_be_sold(self):
        plan = dict(PLAN, time_stop_sessions=2)
        locked = simulate_trade(bars((99.5, 101, 99, 100), (95, 95, 95, 95), (92, 93, 91, 92)), 0, plan, cost_bps=0)
        self.assertEqual((locked["exit_reason"], locked["legs"][-1]["price"]), ("TIME_STOP", 92))
        gapped = simulate_trade(bars((99.5, 101, 99, 100), (95, 95, 95, 95), (90.25, 90.25, 90.25, 90.25),
                                     (80, 82, 79, 81)), 0, plan, cost_bps=0)
        self.assertEqual((gapped["exit_reason"], round(gapped["r_multiple"], 6)), ("GAP_STOP", -2.0))


class SplitTests(unittest.TestCase):
    def test_open_interest_is_not_compared_across_a_split(self):
        dates = [f"2026-01-{day:02d}" for day in range(1, 11)]

        def row(price, oi):
            return {"near_price": price, "total_oi": oi, "near_oi": oi, "next_oi": 0, "near_expiry": "2026-01-29",
                    "contracts": {"2026-01-29": {"oi": oi, "price": price}}}

        futures = {day: row(500.0, 1000) if n < 5 else row(103.0, 5000) for n, day in enumerate(dates)}
        naive, fixed = fo_features(dates, futures), fo_features(dates, futures, [dates[5]])
        self.assertEqual(naive["oi_chg1"][5], 4.0)
        self.assertEqual([fixed[name][5] for name in ("oi_chg1", "oi_chg5", "fut_ret1", "quadrant")],
                         [None, None, None, "NEUTRAL"])
        self.assertEqual(fixed["oi_chg5"][5:], [None] * 5)
        self.assertEqual(fixed["oi_chg1"][6:], [0.0] * 4)

    def test_a_combined_bonus_and_split_applies_both(self):
        text = "Bonus 4:1/ Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share"
        self.assertEqual(parse_purpose(text), [("SPLIT", 0.1), ("BONUS", 0.2)])

    def test_the_exchange_price_overrides_a_misread_action(self):
        series = fx.make_series([(1000, 1000, 1000, 1000, 10, 50.0), (20, 20, 20, 20, 500, 50.0)])
        series.prev_close[1] = 20.0
        day = series.dates[1]
        wrong = adjustment_events(series, [{"ex_date": day, "kind": "SPLIT", "factor": 0.1}])
        self.assertEqual([(e["source"], e["factor"]) for e in wrong], [("PREV_CLOSE", 0.02)])
        right = adjustment_events(series, [{"ex_date": day, "kind": "SPLIT", "factor": 0.1},
                                           {"ex_date": day, "kind": "BONUS", "factor": 0.2}])
        self.assertEqual({e["source"] for e in right}, {"CORPORATE_ACTIONS"})
        series.prev_close[1] = 1000.0  # not restated by the exchange, so the file is all there is
        raw = adjustment_events(series, [{"ex_date": day, "kind": "SPLIT", "factor": 0.02}])
        self.assertEqual([e["source"] for e in raw], ["CORPORATE_ACTIONS"])


class ProofTests(unittest.TestCase):
    def test_an_unmeasured_regime_is_unproven(self):
        stats = {"trades": 80, "expectancy_r": 0.4, "hit_rate": 0.5, "status": "PROVEN", "expectancy_lower_bound": 0.1}
        card = {"setups": {"BREAKOUT_52W": {"version": SETUP_VERSIONS["BREAKOUT_52W"], "overall": stats,
                                            "by_regime": {"RISK_ON": stats}}}}
        self.assertEqual(_track_record(card, "BREAKOUT_52W", "RISK_ON")["status"], "PROVEN")
        record = _track_record(card, "BREAKOUT_52W", "RISK_OFF")
        self.assertEqual((record["status"], record["trades"], record["basis"]), ("UNPROVEN", 80, "overall"))

    def test_a_judge_model_nobody_measured_has_no_effect(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            with contextlib.closing(open_market_db(root / "m.sqlite3")) as db:
                import_market_batch(db, fx.generate_market(root, symbols=30, days=200, seed=5))
                day = trading_dates(db, "2000-01-01", "2100-01-01")[-1]
                universe = prepare_universe(db, day)
                for measured, effect in ((["jev-1.13.0"], "FILTERED"), (["jev-old"], "NONE")):
                    card = proven_scorecard(base_rate=0.9)
                    card["jev"]["models_returned"] = measured
                    client = SequenceClient([0.1])
                    self.assertEqual(jev_proof(card, client)["status"], "PROVEN")
                    result = evaluate_day(universe, day)
                    count = len(result["candidates"])
                    self.assertGreater(count, 0)
                    seen = list(result["candidates"])
                    apply_meta(universe, day, result, scorecard=card, client=client)
                    self.assertEqual({c["jev"]["effect"] for c in seen}, {effect})
                    self.assertEqual(len(result["candidates"]), 0 if effect == "FILTERED" else count)


class ImportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.db = open_market_db(self.root / "m.sqlite3")
        self.addCleanup(self.db.close)

    def load(self, name, text, **options):
        path = self.root / name
        path.write_text(text)
        return import_market_file(self.db, path, **options)

    def test_overlapping_downloads_keep_the_first_sighting(self):
        header = "SYMBOL,SERIES,PURPOSE,EX-DATE\n"
        first = header + "ABC,EQ,Bonus 1:1,16-Oct-2099\n"
        self.load("a.csv", first)
        self.db.execute("UPDATE corporate_actions SET available_at = '2026-10-12T10:00:00Z'")
        self.load("b.csv", first + "XYZ,EQ,Bonus 1:1,17-Oct-2099\n")
        rows = dict(self.db.execute("SELECT symbol, available_at FROM corporate_actions").fetchall())
        self.assertEqual(set(rows), {"ABC", "XYZ"})
        self.assertEqual(rows["ABC"], "2026-10-12T10:00:00Z")
        with self.assertRaises(MarketImportError) as caught:
            self.load("c.csv", header + "ABC,EQ,Bonus 2:1,16-Oct-2099\n")
        self.assertEqual(caught.exception.code, "MARKET_DATA_CONFLICT")

    def test_overlapping_restriction_lists_import(self):
        header, row = "list,symbol,stage,from_date,to_date\n", "ASM,ABC,1,2099-10-16,\n"
        self.load("a.csv", header + row)
        self.db.execute("UPDATE restrictions SET available_at = '2026-10-12T10:00:00Z'")
        self.load("b.csv", header + row + "ASM,XYZ,1,2099-10-16,\n")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM restrictions").fetchone()[0], 2)

    def test_two_filings_in_the_same_second_are_both_kept(self):
        text = ('SYMBOL,SUBJECT,DETAILS,BROADCAST DATE/TIME\nABC,General Updates,Trading window,22-Sep-2026 16:05:12\n'
                'ABC,General Updates,Bagged an order worth Rs 5000 crore,22-Sep-2026 16:05:12\n')
        self.assertEqual(self.load("a.csv", text)["written"], 2)
        self.load("b.csv", text + "ABC,Other,x,22-Sep-2026 16:06:00\n")
        found = announcements_between(self.db, "2026-09-22", "2026-09-22")["ABC"]
        self.assertEqual([row["category"] for row in found].count("ORDER_WIN"), 1)
        self.assertEqual(len(found), 3)

    def test_version_five_announcements_and_their_labels_survive_the_upgrade(self):
        connection = sqlite3.connect(self.root / "old.sqlite3")
        self.addCleanup(connection.close)
        connection.row_factory = sqlite3.Row
        connection.executescript("""
            CREATE TABLE announcements (symbol TEXT NOT NULL, broadcast_at TEXT NOT NULL, subject TEXT NOT NULL,
                details TEXT, category TEXT, category_source TEXT, PRIMARY KEY (symbol, broadcast_at, subject));
            INSERT INTO announcements VALUES ('ABC', '2026-09-22T10:00:00Z', 'Updates', NULL, 'OTHER', 'KEYWORD');
            CREATE TABLE announcement_classifications (classification_id TEXT PRIMARY KEY, symbol TEXT NOT NULL,
                broadcast_at TEXT NOT NULL, subject TEXT NOT NULL, input_sha256 TEXT NOT NULL,
                question_bank_version TEXT NOT NULL, model_requested TEXT NOT NULL, model_returned TEXT NOT NULL,
                judged_at TEXT NOT NULL, confidence REAL NOT NULL, confidence_floor REAL NOT NULL,
                category TEXT NOT NULL, applied_category TEXT NOT NULL, response_json TEXT NOT NULL,
                FOREIGN KEY(symbol, broadcast_at, subject) REFERENCES announcements(symbol, broadcast_at, subject));
            CREATE TRIGGER immutable_announcement_classification_delete BEFORE DELETE ON announcement_classifications
                BEGIN SELECT RAISE(ABORT, 'Announcement classifications are immutable'); END;
            INSERT INTO announcement_classifications VALUES
                ('id', 'ABC', '2026-09-22T10:00:00Z', 'Updates', 'sha', '1', 'm', 'm', '2026-09-22T11:00:00Z',
                 0.9, 0.5, 'ORDER_WIN', 'ORDER_WIN', '{}');
            CREATE TABLE market_schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
            INSERT INTO market_schema_version VALUES (5, '2026-09-01T00:00:00Z');
        """)
        for _ in range(2):  # The second run must change nothing.
            initialize_market_schema(connection)
            self.assertEqual([tuple(row) for row in connection.execute("SELECT * FROM announcements")],
                             [("ABC", "2026-09-22T10:00:00Z", "Updates", "", "OTHER", "KEYWORD")])
            self.assertEqual(connection.execute(
                "SELECT classification_id, response_json FROM announcement_classifications").fetchone()[:], ("id", "{}"))
            self.assertEqual(connection.execute("SELECT MAX(version) FROM market_schema_version").fetchone()[0], 6)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
            connection.execute("DELETE FROM announcement_classifications")
        names = [row[0] for row in connection.execute("SELECT name FROM sqlite_master")]
        self.assertFalse([name for name in names if "_v6" in name])

    def test_a_sector_list_that_arrived_after_the_cutoff_waits_a_day(self):
        text = "Company Name,Industry,Symbol,Series,ISIN Code\nAbc Ltd,Power,ABC,EQ,INE000A01001\n"
        self.load("late.csv", text, kind="index-members", index_name="LATE", available_at="2026-10-09T23:00:00Z")
        self.assertEqual((sector_map(self.db, "2026-10-09"), sector_map(self.db, "2026-10-10")), ({}, {"ABC": "Power"}))
        self.load("early.csv", text + "\n", kind="index-members", index_name="EARLY", available_at="2026-10-08T13:00:00Z")
        self.assertEqual(sector_map(self.db, "2026-10-08"), {"ABC": "Power"})

    def test_damaged_files_name_the_line(self):
        for name, text, options, line, code in (
            ("cut.csv", "SYMBOL,SERIES,PURPOSE,EX-DATE\nABC,EQ,Bonus 1:1,16-Oct-2026\nXYZ,EQ\n", {}, 3, "ROW_TRUNCATED"),
            ("ban.csv", "", {"kind": "fo-ban"}, 1, "DATE_INVALID"),
        ):
            with self.subTest(name=name), self.assertRaises(MarketImportError) as caught:
                self.load(name, text, **options)
            self.assertEqual((caught.exception.line, caught.exception.code), (line, code))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM corporate_actions").fetchone()[0], 0)


class JournalTests(unittest.TestCase):
    def test_a_halted_pick_closes_instead_of_staying_open(self):
        with tempfile.TemporaryDirectory() as temporary:
            with contextlib.closing(open_market_db(pathlib.Path(temporary) / "m.sqlite3")) as db:
                series = bars((99.5, 101, 99, 100), (80, 80, 80, 80), (64, 64, 64, 64))
                sessions = later_sessions(series, 8)
                insert = ("INSERT INTO bars (symbol, series, trade_date, open, high, low, close, volume, available_at) "
                          "VALUES (?, 'EQ', ?, ?, ?, ?, ?, 1000, ?)")
                for i, day in enumerate(series.dates):
                    db.execute(insert, ("HALT", day, series.open[i], series.high[i], series.low[i], series.close[i],
                                        f"{day}T13:00:00Z"))
                for day in sessions:
                    db.execute(insert, ("LIVE", day, 10, 10, 10, 10, f"{day}T13:00:00Z"))
                db.execute("INSERT INTO journal (scan_date, symbol, setup, setup_version, rank, regime, plan_json, "
                           "judge_json, recorded_at) VALUES (?, 'HALT', 'BREAKOUT_52W', 1, 1, 'RISK_ON', ?, '{}', ?)",
                           (sessions[0], json.dumps(PLAN), f"{sessions[0]}T13:00:00Z"))
                self.assertEqual(journal.update_outcomes(db, sessions[len(series)])["open"], 1)
                self.assertEqual(journal.update_outcomes(db, sessions[-1])["closed"], 1)
                trade, = journal.closed_trades(db, forward_only=False)
                self.assertAlmostEqual(trade["r_multiple"], -3.6)


if __name__ == "__main__":
    unittest.main()

"""The fast replay must be indistinguishable from rebuilding the universe every session."""

import contextlib
import pathlib
import random
import tempfile
import unittest
from unittest import mock

import market_fixtures as fx
from stockex.backtest import run_backtest
from stockex.backtest.replay import build_replay, has_late_rows
from stockex.jev.announcements import announcement_hash
from stockex.market.importers import import_market_batch
from stockex.market.queries import restrictions_on, trading_dates
from stockex.market.schema import open_market_db
from stockex.signals.scan import evaluate_day, prepare_universe

SETUP_PARAMS = {"deal_min_value": 1e6, "breakout_volume": 1.0, "gap_min": 0.01, "gap_volume": 1.0, "vcp_volume": 0.8,
                "vcp_max_contraction": 1.1, "accumulation_delivery": 1.05, "accumulation_range": 0.12,
                "buildup_oi": 0.01, "covering_oi": 0.01, "covering_price": 0.01, "min_bars_52w": 60}
RISK = {"min_traded_value": 1e6, "min_reward_risk": 1.0, "max_atr_stop": 5.0}


@contextlib.contextmanager
def market(seed, *, symbols=24, days=170):
    """A synthetic market with every feature whose visibility can change over time."""
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory() as temporary:
        root = pathlib.Path(temporary)
        files = fx.generate_market(root, symbols=symbols, days=days, fo_symbols=8, seed=seed)
        with contextlib.closing(open_market_db(root / "m.sqlite3")) as db:
            import_market_batch(db, files)
            dates = trading_dates(db, "2000-01-01", "2100-01-01")
            names = [f"SYM{i:02d}" for i in range(symbols)]
            stamp = "T13:00:00Z"
            with db:
                for n, name in enumerate(rng.sample(names, 6)):
                    ex, factor = dates[rng.randrange(90, 160)], rng.choice((0.2, 0.5, 10.0))
                    db.execute("UPDATE bars SET open=open/?, high=high/?, low=low/?, close=close/?, "
                               "prev_close=prev_close/?, volume=CAST(volume*? AS INTEGER) "
                               "WHERE symbol=? AND trade_date<?", (factor,) * 6 + (name, ex))
                    if n % 3 == 0:
                        continue  # Leave this one to be inferred from PREV_CLOSE.
                    published = ex if n % 3 == 1 else dates[min(len(dates) - 1, dates.index(ex) + 7)]
                    if n % 3 == 2:  # PREV_CLOSE left raw: nothing reveals the split until it is published.
                        db.execute("UPDATE bars SET prev_close=prev_close/? WHERE symbol=? AND trade_date=?",
                                   (factor, name, ex))
                    db.execute("INSERT INTO corporate_actions (symbol, ex_date, purpose, kind, factor, available_at) "
                               "VALUES (?,?,?,?,?,?)", (name, ex, "split", "SPLIT", factor, published + stamp))
                # A split published before it takes effect.
                db.execute("INSERT INTO corporate_actions (symbol, ex_date, purpose, kind, factor, available_at) "
                           "VALUES (?,?,?,?,?,?)", (names[0], dates[150], "bonus", "BONUS", 0.5, dates[120] + stamp))
                for industry_day in (dates[60], dates[140]):
                    for i, name in enumerate(names):
                        # Two names form an industry too small for a sector average.
                        industry = "PAIR" if i < 2 else f"IND{(i + (industry_day == dates[140])) % 5}"
                        db.execute("INSERT INTO index_members (index_name, symbol, industry, as_of_date) VALUES (?,?,?,?)",
                                   ("NIFTY 500", name, industry, industry_day))
                for i in range(120):
                    name, day = rng.choice(names), dates[rng.randrange(80, 168)]
                    clock, subject = rng.choice(("09:00:00", "13:00:00", "13:00:30", "14:30:00")), f"Update {i}"
                    source = rng.choice((("OTHER", "KEYWORD"), ("RESULTS", "KEYWORD")))
                    db.execute("INSERT INTO announcements VALUES (?,?,?,?,?,?)",
                               (name, f"{day}T{clock}Z", subject, "", *source))
                    if source[0] == "OTHER" and i % 2:
                        judged = dates[min(len(dates) - 1, dates.index(day) + rng.randrange(1, 6))]
                        db.execute("INSERT INTO announcement_classifications VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (f"id{i}", name, f"{day}T{clock}Z", subject, announcement_hash(subject, ""), "1", "m",
                                    "m", judged + stamp, 0.9, 0.6, "ORDER_WIN", "ORDER_WIN", "{}"))
                for i in range(60):
                    index = rng.randrange(90, 165)
                    published = dates[index + rng.choice((0, 0, 2))]
                    db.execute("INSERT INTO deals (deal_date, symbol, client, side, quantity, price, kind, available_at) "
                               "VALUES (?,?,?,?,?,?,?,?)", (dates[index], rng.choice(names), f"C{i % 9}",
                                                            rng.choice(("BUY", "BUY", "SELL")), 50_000, 100.0, "BULK",
                                                            published + stamp))
                for name in rng.sample(names, 4):
                    day = dates[rng.randrange(100, 160)]
                    db.execute("INSERT INTO restrictions VALUES (?,?,?,?,?,?)", ("ASM", name, "1", day, None, day + stamp))
            yield db, dates


class ReplayEquivalenceTests(unittest.TestCase):
    def test_every_session_matches_a_full_rebuild(self):
        for seed in (1, 2, 3):
            with self.subTest(seed=seed), market(seed) as (db, dates):
                days = dates[100:165]
                replay = build_replay(db, days[0], days, dates[-1])
                self.assertIsNotNone(replay)
                candidates = catalysts = sectors = 0
                for day in days:
                    direct = prepare_universe(db, day, start=days[0])
                    fast = replay.universe(day)
                    self.assertEqual(list(direct.features), list(fast.features))
                    for symbol, f in direct.features.items():
                        i, g = f.index_of(day), fast.features[symbol]
                        self.assertEqual(i, g.index_of(day))
                        if i is None:
                            continue
                        self.assertEqual(f.at(i), g.at(i), (day, symbol))
                        self.assertEqual(f.series.close, g.series.close[:i + 1])
                        self.assertEqual(f.series.volume, g.series.volume[:i + 1])
                        sectors += f.at(i)["rs_sector20"] is not None
                    options = dict(setup_params=SETUP_PARAMS, risk_params=RISK,
                                   restrictions=restrictions_on(db, day))
                    expected, actual = (evaluate_day(u, day, **options) for u in (direct, fast))
                    self.assertEqual(expected, actual, day)
                    candidates += len(expected["candidates"])
                    catalysts += sum(c["catalyst"] is not None for c in expected["candidates"])
                # The comparison is only worth something if the interesting paths ran.
                self.assertGreater(candidates, 50)
                self.assertGreater(catalysts, 5)
                self.assertGreater(sectors, 500)

    def test_backtest_reports_are_identical(self):
        with market(11) as (db, dates):
            options = dict(setup_params=SETUP_PARAMS, risk_params=RISK)
            fast = run_backtest(db, dates[100], dates[160], **options)
            direct = run_backtest(db, dates[100], dates[160], fast=False, **options)
        self.assertGreater(fast["overall"]["trades"], 30)
        self.assertEqual(direct, fast)

    def test_late_rows_use_the_direct_method(self):
        with market(4) as (db, dates):
            self.assertFalse(has_late_rows(db, dates[0], dates[-1]))
            with db:
                db.execute("UPDATE bars SET available_at=? WHERE symbol='SYM03' AND trade_date=?",
                           (dates[131] + "T13:00:00Z", dates[130]))
            self.assertIsNone(build_replay(db, dates[100], dates[100:150], dates[-1]))
            with mock.patch("stockex.backtest.engine.prepare_universe", wraps=prepare_universe) as direct:
                run_backtest(db, dates[128], dates[132])
            self.assertEqual(direct.call_count, 5)


if __name__ == "__main__":
    unittest.main()

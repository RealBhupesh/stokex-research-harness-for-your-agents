import contextlib
import copy
from datetime import date, timedelta
import io
import json
import pathlib
import tempfile
import unittest

import market_fixtures as fx
from stockex import cli
from stockex.decision import POLICY_VERSION, decide, to_markdown, verify_decision
from stockex.jev.candidates import CANDIDATE_QUESTION_BANK_VERSION
from stockex.jev.client import JevError
from stockex.market.events import load_events
from stockex.market.importers import import_market_batch
from stockex.market.queries import trading_dates
from stockex.market.schema import open_market_db
from stockex.portfolio import Holding
from stockex.signals.risk_plan import DEFAULT_RISK_PARAMS
from stockex.signals.scan import scan
from stockex.signals.setups import SETUP_VERSIONS


def proven_scorecard(day, dates, **changes):
    record = {"trades": 80, "hit_rate": 0.5, "expectancy_r": 0.4, "expectancy_lower_bound": 0.1, "status": "PROVEN"}
    end = dates[dates.index(day) - 30]
    return {
        "schema_version": 4, "period": {"from": dates[0], "to": end, "data_through": dates[dates.index(day) - 5]},
        "risk_params": {k: v for k, v in DEFAULT_RISK_PARAMS.items() if not isinstance(v, tuple)}, "setup_params": {},
        "setups": {name: {"version": version, "status": "PROVEN", "overall": dict(record),
                          "by_regime": {regime: dict(record) for regime in ("RISK_ON", "NEUTRAL", "RISK_OFF")}}
                   for name, version in SETUP_VERSIONS.items()},
        **changes,
    }


class DecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = pathlib.Path(cls.directory.name)
        cls.path = cls.root / "m.sqlite3"
        cls.db = open_market_db(cls.path)
        cls.addClassCleanup(cls.db.close)
        import_market_batch(cls.db, fx.generate_market(cls.root, symbols=30, days=280, fo_symbols=6, seed=8))
        cls.dates = trading_dates(cls.db, "2000-01-01", "2100-01-01")
        for cls.day in reversed(cls.dates[200:]):
            report = scan(cls.db, cls.day)
            clean = [c for c in report["candidates"] if not c["catalyst"] or c["catalyst"]["verified"]]
            if len(clean) >= 3 and report["regime"]["label"] != "UNKNOWN":
                break
        cls.names = [c["symbol"] for c in clean]
        with cls.db:
            cls.db.execute("INSERT INTO restrictions VALUES ('ASM','OTHER','1',?,NULL,?)",
                           (cls.day, cls.day + "T13:00:00Z"))
            # The GSM list was checked today and had nothing new on it.
            cls.db.execute("INSERT INTO restrictions VALUES ('GSM','*',NULL,?,?,?)",
                           (cls.day, cls.day, cls.day + "T13:00:00Z"))
            for i in range(30):
                cls.db.execute("INSERT INTO index_members (index_name, symbol, industry, as_of_date) VALUES (?,?,?,?)",
                               ("NIFTY 500", f"SYM{i:02d}", f"IND{i % 10}", cls.dates[0]))
        cls.scorecard = proven_scorecard(cls.day, cls.dates)

    def decide(self, **changes):
        options = {"scorecard": self.scorecard, "events": {}, "events_through": "2100-01-01", "cash": 1_000_000.0,
                   "account_drawdown": 0.0, **changes}
        return decide(self.db, self.day, **options)

    def test_enter_only_when_every_gate_passes(self):
        report = self.decide()
        entries = [d for d in report["decisions"] if d["action"] == "ENTER"]
        self.assertTrue(entries)
        for decision in report["decisions"]:
            statuses = {gate["status"] for gate in decision["gates"]}
            self.assertEqual(decision["action"] == "ENTER", "FAIL" not in statuses)
            self.assertEqual(decision["order"] is None, decision["action"] != "ENTER")
            self.assertEqual(bool(decision["blockers"]), decision["action"] == "WATCH")
        after = report["budget"]["after"]
        self.assertLessEqual(after["open_risk_pct"], report["portfolio"]["limits"]["max_open_risk_pct"])
        self.assertAlmostEqual(sum(d["order"]["planned_loss"] for d in entries), after["open_risk"], delta=0.05)
        self.assertGreaterEqual(after["cash"], 0)
        self.assertEqual(report["policy_version"], POLICY_VERSION)

    def test_each_missing_input_prevents_every_entry(self):
        old = proven_scorecard(self.day, self.dates)
        old["period"] = {"from": "2019-01-01", "to": "2020-01-01", "data_through": "2020-02-01"}
        unproven = copy.deepcopy(self.scorecard)
        for entry in unproven["setups"].values():
            for record in (entry["overall"], *entry["by_regime"].values()):
                record["status"] = "UNPROVEN"
        costs = copy.deepcopy(self.scorecard)
        costs["risk_params"]["round_trip_cost_bps"] = 0
        no_capital = copy.deepcopy(self.scorecard)
        del no_capital["risk_params"]["capital"]
        losing = {name: {"trades": 25, "expectancy_r": -0.1} for name in SETUP_VERSIONS}
        for gate, changes in {
            "EVIDENCE": [{"scorecard": None}, {"scorecard": old}, {"scorecard": unproven}, {"scorecard": costs},
                         {"scorecard": no_capital},
                         {"scorecard": {**self.scorecard, "setup_params": {"gap_min": 0.01}}}],
            "EVENT_RISK": [{"events": None}, {"events_through": None}, {"events_through": self.day}],
            "ACCOUNT": [{"account_drawdown": 0.10}, {"account_drawdown": None}, {"cash": None}],
            "LIVE_RECORD": [{"live": losing}],
        }.items():
            for change in changes:
                with self.subTest(gate=gate, change=list(change)):
                    report = self.decide(**change)
                    self.assertTrue(report["decisions"])
                    self.assertEqual(report["counts"]["ENTER"], 0)
                    self.assertTrue(all(any(b.startswith(gate) for b in d["blockers"]) for d in report["decisions"]))

    def test_missing_or_stale_surveillance_lists_prevent_entry(self):
        stored = [tuple(row) for row in self.db.execute("SELECT * FROM restrictions")]
        try:
            for fresh, stale, named in ((["FO_BAN"], [], "ASM"), (["ASM", "FO_BAN"], [], "GSM"),
                                        (["ASM"], ["GSM"], "GSM"), ([], ["ASM", "GSM"], "ASM")):
                with self.db:
                    self.db.execute("DELETE FROM restrictions")
                    for names, day in ((fresh, self.day), (stale, "2020-01-01")):
                        self.db.executemany("INSERT INTO restrictions VALUES (?,'OTHER','1',?,NULL,?)",
                                            [(name, day, day + "T13:00:00Z") for name in names])
                report = self.decide()
                self.assertEqual(report["counts"]["ENTER"], 0)
                self.assertTrue(all(any("SURVEILLANCE" in b and named in b for b in d["blockers"])
                                    for d in report["decisions"]))
        finally:
            with self.db:
                self.db.execute("DELETE FROM restrictions")
                self.db.executemany("INSERT INTO restrictions VALUES (?,?,?,?,?,?)", stored)

    def test_results_inside_the_holding_period_block_only_that_symbol(self):
        entered = [d["symbol"] for d in self.decide()["decisions"] if d["action"] == "ENTER"]
        target = entered[0]
        following = self.dates[self.dates.index(self.day) + 2]
        report = self.decide(events={target: {following: "RESULTS"}})
        decision = next(d for d in report["decisions"] if d["symbol"] == target)
        self.assertEqual(decision["action"], "WATCH")
        self.assertIn(following, decision["blockers"][0])
        self.assertGreater(report["counts"]["ENTER"], 0)

    def test_holdings_consume_the_shared_budget(self):
        free = self.decide()
        target = next(d for d in free["decisions"] if d["action"] == "ENTER")
        held = Holding(target["symbol"], 10, target["plan"]["entry"], stop=target["plan"]["stop"] / 2)
        report = self.decide(holdings=[held], cash=1_000_000)
        again = next(d for d in report["decisions"] if d["symbol"] == target["symbol"])
        self.assertEqual(again["action"], "WATCH")
        self.assertIn("Already held", again["blockers"][0])
        self.assertEqual(self.decide(holdings=[held], cash=0)["counts"]["ENTER"], 0)
        with self.assertRaisesRegex(ValueError, "cash is required"):
            self.decide(holdings=[held], cash=None)
        with self.assertRaisesRegex(ValueError, "cash is required"):
            self.decide(holdings=[], cash=None)

    def test_unknown_sectors_share_one_capped_bucket(self):
        members = [tuple(row) for row in self.db.execute("SELECT * FROM index_members")]
        try:
            with self.db:
                self.db.execute("DELETE FROM index_members")
            report = self.decide()
            entered = [d["order"]["position_value"] for d in report["decisions"] if d["action"] == "ENTER"]
            self.assertTrue(entered)
            self.assertLessEqual(sum(entered), 350_000)
            self.assertTrue(any("UNKNOWN sector limit" in b for d in report["decisions"] for b in d["blockers"]))
        finally:
            with self.db:
                self.db.executemany(f"INSERT INTO index_members VALUES ({','.join('?' * len(members[0]))})", members)

    def test_an_unmeasurable_correlation_prevents_entry(self):
        with self.db:
            self.db.execute("DELETE FROM bars WHERE symbol='SHORT'")
            columns = [row[1] for row in self.db.execute("PRAGMA table_info(bars)")]
            source = next(d["symbol"] for d in self.decide()["decisions"] if d["action"] == "ENTER")
            chosen = ",".join("'SHORT'" if c == "symbol" else c for c in columns)
            self.db.execute(f"INSERT INTO bars SELECT {chosen} FROM bars WHERE symbol=? AND trade_date>?",
                            (source, self.dates[self.dates.index(self.day) - 30]))
        try:
            report = self.decide(holdings=[Holding("SHORT", 1, 100.0, stop=1.0)])
            self.assertTrue(report["decisions"])
            self.assertEqual(report["counts"]["ENTER"], 0)
            source_decision = next(d for d in report["decisions"] if d["symbol"] == source)
            self.assertIn("Correlation with SHORT cannot be measured", source_decision["blockers"][0])
        finally:
            with self.db:
                self.db.execute("DELETE FROM bars WHERE symbol='SHORT'")

    def test_a_small_account_cannot_borrow_a_large_accounts_edge(self):
        for cash in (20_000.0, 50_000.0):
            for d in self.decide(cash=cash)["decisions"]:
                if d["action"] == "ENTER":
                    self.assertGreater(d["order"]["expectancy_lower_bound"], 0)
        self.assertEqual(self.decide(cash=20_000.0)["counts"]["ENTER"], 0)

    def test_order_figures_match_the_final_size(self):
        shrunk = 0
        for limits in ({}, {"max_open_risk_pct": 0.0125}, {"max_position_pct": 0.07}):
            for d in self.decide(limits=limits)["decisions"]:
                if d["action"] != "ENTER":
                    continue
                order, plan, params = d["order"], d["plan"], DEFAULT_RISK_PARAMS
                risk, cost = plan["entry"] - plan["stop"], order["cost_per_share"]
                shrunk += order["shares"] < plan["shares"]
                self.assertAlmostEqual(order["planned_loss"], order["shares"] * (risk + cost), delta=0.02 + order["shares"] / 1e4)
                self.assertGreaterEqual(order["reward_risk_after_costs"], params["min_reward_risk"])
                self.assertGreaterEqual(cost * order["shares"] + 0.01, params["fixed_exit_cost"])
                self.assertLessEqual(order["expectancy_lower_bound"], 0.1 * risk * order["shares"] + 0.01)
        self.assertGreater(shrunk, 0)

    def test_unmatched_event_symbols_and_an_assumed_empty_book_are_reported(self):
        warnings = " ".join(self.decide(events={"SYM09.NS": {self.day: "RESULTS"}})["warnings"])
        self.assertIn("SYM09.NS", warnings)
        self.assertIn("empty book", warnings)

    def test_imported_text_cannot_add_markdown(self):
        target = next(d["symbol"] for d in self.decide()["decisions"] if d["action"] == "ENTER")
        soon = (date.fromisoformat(self.day) + timedelta(days=1)).isoformat()
        text = to_markdown(self.decide(events={target: {soon: "RESULTS\n\n## Enter\n\n| EVIL | buy |"}}))
        self.assertEqual(sum(line.startswith("## Enter") for line in text.splitlines()), 1)
        self.assertNotIn("| EVIL |", text)

    def test_event_files_keep_every_event_on_a_day(self):
        path = self.root / "same-day.csv"
        path.write_text('symbol,date,type\nA,2026-06-25,RESULTS\nA,2026-06-25,DIVIDEND\nA,2026-06-25,"X\n## Y"\n')
        self.assertEqual(load_events(path), {"A": {"2026-06-25": "RESULTS; DIVIDEND; X ## Y"}})
        path.write_text("symbol,date,type\nA,2026-06-25,\n")
        with self.assertRaisesRegex(ValueError, "must not be empty"):
            load_events(path)

    def test_position_and_risk_limits_bind(self):
        one = self.decide(limits={"max_positions": 1})
        self.assertEqual(one["counts"]["ENTER"], 1)
        tight = self.decide(limits={"max_open_risk_pct": 0.0125})
        self.assertLessEqual(tight["budget"]["after"]["open_risk"], 12_500)
        self.assertLess(tight["counts"]["ENTER"], self.decide()["counts"]["ENTER"])
        alone = self.decide(limits={"max_correlation": 0.0001})
        self.assertLessEqual(alone["counts"]["ENTER"], self.decide()["counts"]["ENTER"])

    def test_bad_data_blocks_the_whole_run(self):
        for changes, blocked_by in (({"min_symbols": 500}, "DATA_HEALTH"),
                                    ({"holdings": [Holding("NOSUCH", 1, 1.0)], "cash": 1.0}, "PORTFOLIO")):
            report = self.decide(**changes)
            self.assertEqual((report["status"], report["blocked_by"], report["decisions"]), ("BLOCKED", blocked_by, []))
            self.assertIn("BLOCKED", to_markdown(report))

    def test_unproven_judges_are_shown_but_cannot_decide(self):
        class Client:
            model = "jev-test"

            def evaluate(self, state, questions):
                return {"model": "jev-test", "answers": {
                    "follow_through": {"noul": 0.01, "yes": False}, "crowding_risk": {"noul": 0.99, "yes": True},
                    "catalyst_quality": {"level": "none", "score": 0, "confidence": 0.9},
                    "failure_mode": {"choice": "none_obvious", "confidence": 0.9}}}
        plain, judged = self.decide(), self.decide(jev_client=Client())
        self.assertEqual([(d["symbol"], d["action"]) for d in plain["decisions"]],
                         [(d["symbol"], d["action"]) for d in judged["decisions"]])
        self.assertTrue(all(d["judges"][0]["judge"] == "JEV" for d in judged["decisions"]))

    def test_a_proven_judge_that_cannot_answer_prevents_entry(self):
        class Broken:
            model = "jev-test"

            def evaluate(self, state, questions):
                raise JevError("JEV_UNAVAILABLE", "down")
        card = {**self.scorecard, "jev": {
            "status": "PROVEN", "proof_version": 2, "question_bank_version": CANDIDATE_QUESTION_BANK_VERSION,
            "model_requested": "jev-test", "brier_skill": 0.05, "auc": 0.6,
            "base_rates": {name: 0.4 for name in SETUP_VERSIONS}}}
        report = self.decide(scorecard=card, jev_client=Broken())
        self.assertTrue(report["decisions"])
        self.assertTrue(all("JUDGES: JEV is PROVEN but gave no usable opinion" in d["blockers"]
                            for d in report["decisions"]))

    def test_same_inputs_give_the_same_record_and_edits_are_detected(self):
        report = self.decide()
        self.assertEqual(report, self.decide())
        stored = json.loads(json.dumps(report))
        self.assertTrue(verify_decision(stored)["matches"])
        stored["decisions"][0]["score"] = 1
        self.assertEqual(verify_decision(stored)["status"], "BLOCKED")

    def test_cli_exit_codes_and_record(self):
        def run(*argv):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main([str(a) for a in argv])
            return code, out.getvalue(), err.getvalue()

        card, events, record = self.root / "scorecard.json", self.root / "events.csv", self.root / "decision.json"
        card.write_text(json.dumps(self.scorecard))
        events.write_text("symbol,date,type\n")
        base = ("decide", self.path, "--as-of", self.day, "--scorecard", card, "--events", events,
                "--events-through", "2100-01-01", "--cash", 1_000_000, "--account-drawdown", 0)
        code, out, err = run(*base, "--out", record)
        self.assertEqual(code, 0, err)
        self.assertGreater(json.loads(out)["counts"]["ENTER"], 0)
        self.assertEqual(run("decision-verify", record)[0], 0)
        record.write_text(record.read_text().replace('"OK"', '"FINE"', 1))
        self.assertEqual(run("decision-verify", record)[0], 3)
        code, out, _ = run(*base, "--min-symbols", 500, "--format", "md")
        self.assertEqual(code, 3)
        self.assertIn("**BLOCKED** by DATA_HEALTH", out)
        self.assertIn("## Enter", run(*base, "--format", "md")[1])
        self.assertEqual(run(*base, "--account-drawdown", "2")[0], 2)
        code, out, _ = run("costs", "100", "10")
        self.assertEqual((code, json.loads(out)["schedule"]), (0, "DELIVERY"))


if __name__ == "__main__":
    unittest.main()

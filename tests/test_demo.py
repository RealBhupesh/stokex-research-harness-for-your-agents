import json
import pathlib
import random
import statistics
import tempfile
import unittest

from stockex.decision import verify_decision
from stockex.demo import _fair_day, run_demo
from stockex.html_report import decision_html


class DemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.out = pathlib.Path(directory.name) / "demo"
        cls.result = run_demo(cls.out)
        cls.decision = json.loads((cls.out / "decision.json").read_text())

    def test_demo_finds_no_edge_in_fair_prices_and_says_it_is_synthetic(self):
        self.assertEqual((self.result["proven_setups"], self.result["counts"]["ENTER"]), ([], 0))
        self.assertGreater(self.result["counts"]["WATCH"], 0)
        self.assertGreater(self.result["backtest_trades"], 30)
        self.assertIn("SYNTHETIC", (self.out / "decision.md").read_text())
        self.assertIn("Synthetic data", (self.out / "decision.html").read_text())
        self.assertTrue(verify_decision(self.decision)["matches"])
        # Fairness: only the evidence gate should be stopping the listed candidates' entry.
        for item in self.decision["decisions"]:
            self.assertTrue(any(b.startswith("EVIDENCE") for b in item["blockers"]))

    def test_an_existing_folder_is_left_alone(self):
        before = sorted(p.name for p in self.out.iterdir())
        with self.assertRaises(FileExistsError):
            run_demo(self.out)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), before)

    def test_fair_prices_have_no_drift(self):
        rng = random.Random(1)
        moves = [_fair_day(rng, 100.0, 0.03) for _ in range(20_000)]
        for column in (0, 3):
            values = [day[column] / 100 - 1 for day in moves]
            self.assertLess(abs(statistics.mean(values)), 4 * statistics.stdev(values) / len(values) ** 0.5)
        self.assertTrue(all(low <= min(o, c) and high >= max(o, c) for o, high, low, c in moves))

    def test_html_escapes_everything_and_loads_nothing(self):
        hostile = '<img src=x onerror=alert(1)>"\'&'
        report = json.loads(json.dumps(self.decision))
        first = report["decisions"][0]
        first.update(symbol=hostile, setup=hostile, action=hostile)
        for gate in first["gates"]:
            gate.update(gate=hostile, status=hostile, detail=hostile)
        report["regime"]["label"] = report["as_of"] = report["advisory"] = hostile
        report["portfolio"]["positions"][0].update(symbol=hostile, action=hostile)
        page = decision_html(report, notice=hostile)
        self.assertNotIn("<img", page)
        self.assertNotIn('"\'&', page)
        for banned in ("<script", "http://", "https://", "url("):
            self.assertNotIn(banned, page)
        self.assertIn("default-src 'none'", page)

    def test_blocked_and_enter_decisions_render(self):
        blocked = {"status": "BLOCKED", "as_of": "2026-01-01", "research_cutoff": "x", "blocked_by": "DATA_HEALTH",
                   "data_health": {"issues": [{"severity": "BLOCK", "code": "STALE", "message": "No bars"}]},
                   "decision_sha256": "0" * 64}
        self.assertIn("STALE: No bars", decision_html(blocked))
        report = json.loads(json.dumps(self.decision))
        plan = report["decisions"][0]["plan"]
        report["decisions"][0].update(action="ENTER", blockers=[], order={
            "shares": 12, "trigger": plan["entry"], "stop": plan["stop"], "t1": plan["t1"], "t2": plan["t2"],
            "planned_loss": 1234.0, "time_stop_sessions": 5})
        self.assertIn("₹1,234", decision_html(report))


if __name__ == "__main__":
    unittest.main()

import contextlib
from datetime import date, timedelta
import io
import json
import pathlib
import shutil
import tempfile
import unittest

import market_fixtures as fx
from stockex import cli
from stockex.agents.tools import ServerConfig, TOOLS
from stockex.decision import verify_decision
from stockex.market.importers import MarketImportError
from stockex.workspace import init_workspace, load_settings, run_daily, workspace_config


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = pathlib.Path(directory.name)
        source = cls.root / "source"
        source.mkdir()
        fx.generate_market(source, symbols=30, days=200, fo_symbols=4, seed=5)
        cls.base = cls.root / "base"
        init_workspace(cls.base)
        for path in source.glob("*.csv"):
            shutil.copy(path, cls.base / "downloads" / path.name)
        cls.settings(cls.base, min_symbols=20)
        cls.first = run_daily(cls.base)
        cls.day = cls.first["as_of"]
        cls.today = date.fromisoformat(cls.day)
        cls.lists = f"list,symbol,stage,from_date,to_date\nASM,*,,{cls.day},{cls.day}\nGSM,*,,{cls.day},{cls.day}\n"

    @staticmethod
    def settings(folder, **changes):
        path = folder / "settings.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    def workspace(self, **changes):
        folder = self.root / self.id().rsplit(".", 1)[1]
        shutil.copytree(self.base, folder)
        self.settings(folder, **{"cash": 500_000, "peak_equity": 520_000, "account_as_of": self.day,
                                 "events_through": (self.today + timedelta(days=60)).isoformat(), **changes})
        return folder

    def record(self, result):
        return json.loads(pathlib.Path(result["record"]).read_text())

    def test_a_fresh_folder_says_what_is_missing_and_enters_nothing(self):
        self.assertEqual((self.first["status"], self.first["counts"]["ENTER"]), ("OK", 0))
        text = " ".join(self.first["to_do"])
        for needed in ("cash", "events_through", "--backtest", "ASM", "GSM"):
            self.assertIn(needed, text)
        self.assertGreater(self.first["files_imported"], 300)

    def test_init_never_overwrites(self):
        folder = self.workspace()
        before = (folder / "settings.json").read_text()
        self.assertEqual(init_workspace(folder)["created"], [])
        self.assertEqual((folder / "settings.json").read_text(), before)
        self.assertEqual(folder.parent.joinpath("base").stat().st_mode & 0o077, 0)

    def test_the_whole_routine_with_a_complete_account(self):
        folder = self.workspace()
        (folder / "downloads" / "lists.csv").write_text(self.lists)
        result = run_daily(folder, today=self.today, backtest=True)
        self.assertEqual(result["to_do"], [])
        self.assertEqual(result["files_imported"], 1)
        record = self.record(result)
        self.assertGreaterEqual(len(record["decisions"]), 2)
        self.assertTrue(verify_decision(record)["matches"])
        self.assertAlmostEqual(record["inputs"]["account_drawdown"], 1 - 500 / 520)
        self.assertEqual(record["portfolio"]["equity"], 500_000)
        for decision in record["decisions"]:
            gates = {gate["gate"]: gate["status"] for gate in decision["gates"]}
            self.assertEqual((gates["ACCOUNT"], gates["SURVEILLANCE"], gates["EVENT_RISK"]), ("PASS",) * 3)
            self.assertFalse(any("scorecard ended" in b or "different trade" in b for b in decision["blockers"]))
        self.assertEqual(result["open"], str(folder / "latest.html"))
        # The same inputs give the same record; nothing is written twice.
        again = run_daily(folder, today=self.today)
        self.assertEqual((again["record"], again["picks_recorded"]), (result["record"], 0))
        # Other inputs add a record and keep the first.
        self.settings(folder, cash=400_000)
        self.assertNotEqual(run_daily(folder, today=self.today)["record"], result["record"])
        self.assertTrue(pathlib.Path(result["record"]).is_file())

    def test_a_proven_setup_reaches_an_order(self):
        folder = self.workspace()
        (folder / "downloads" / "lists.csv").write_text(self.lists)
        run_daily(folder, today=self.today, backtest=True)
        self.assertEqual(run_daily(folder, today=self.today)["enter"], [])
        # These random prices prove nothing, so mark the setups PROVEN by hand to reach the last step.
        card = json.loads((folder / "scorecard.json").read_text())
        for setup in card["setups"].values():
            setup["status"] = "PROVEN"
            setup["overall"].update(status="PROVEN", trades=80, hit_rate=0.5, expectancy_r=0.5, expectancy_lower_bound=0.4)
            setup["by_regime"] = dict.fromkeys(("RISK_ON", "NEUTRAL", "RISK_OFF"), setup["overall"])
        (folder / "scorecard.json").write_text(json.dumps(card))
        result = run_daily(folder, today=self.today)
        self.assertTrue(result["enter"])
        for order in result["enter"]:
            self.assertLessEqual(order["planned_loss"], 500_000 * 0.01 + 1)
            self.assertIn(order["symbol"], (folder / "latest.html").read_text())

    def test_a_stale_or_incomplete_account_is_treated_as_missing(self):
        old = (self.today - timedelta(days=6)).isoformat()
        for number, (changes, expected) in enumerate((
                ({"account_as_of": old}, "6 days before"), ({"account_as_of": None}, "account_as_of"),
                ({"cash": 0}, "account is empty"), ({"peak_equity": None}, "peak_equity"), ({"cash": None}, "Set cash"))):
            with self.subTest(changes=changes):
                folder = self.root / f"stale{number}"
                shutil.copytree(self.base, folder)
                self.settings(folder, **{"cash": 500_000, "peak_equity": 500_000, "account_as_of": self.day, **changes})
                result = run_daily(folder, today=self.today)
                self.assertIn(expected, " ".join(result["to_do"]))
                self.assertIsNone(self.record(result)["inputs"]["account_drawdown"])
                self.assertEqual(result["counts"]["ENTER"], 0)

    def test_a_bad_file_stops_the_run_and_imports_nothing(self):
        folder = self.workspace()
        (folder / "downloads" / "zz.csv").write_text("what,is,this\n1,2,3\n")
        with self.assertRaises(MarketImportError) as caught:
            run_daily(folder, today=self.today)
        self.assertTrue(caught.exception.path.endswith("zz.csv"))

    def test_missing_sessions_and_old_data_are_reported(self):
        folder = self.workspace()
        (folder / "market.sqlite3").unlink()
        gone = (self.today - timedelta(days=14)).isoformat()
        stamp = date.fromisoformat(gone).strftime("%d%m%Y")
        removed = [p for p in (folder / "downloads").iterdir() if stamp in p.name or gone.replace("-", "") in p.name]
        self.assertTrue(removed)
        for path in removed:
            path.unlink()
        result = run_daily(folder, today=self.today + timedelta(days=9))
        self.assertEqual(result["data"]["weekdays_without_prices"], [gone])
        self.assertIn("9 days old", " ".join(result["to_do"]))

    def test_settings_are_strict(self):
        folder = self.workspace()
        for changes in ({"cahs": 1}, {"cash": -1}, {"cash": True}, {"peak_equity": 0}, {"risk_per_trade": 0.5},
                        {"risk_per_trade": None}, {"account_as_of": "yesterday"}, {"top": 0}, {"limits": []}):
            with self.subTest(changes=changes):
                original = (folder / "settings.json").read_text()
                self.settings(folder, **changes)
                with self.assertRaisesRegex(ValueError, "settings.json"):
                    load_settings(folder)
                (folder / "settings.json").write_text(original)

    def test_an_agent_can_be_pointed_at_the_folder(self):
        folder = self.workspace()
        config = ServerConfig(**workspace_config(folder))
        self.assertEqual((config.cash, config.holdings), (500_000, folder / "holdings.csv"))
        self.assertEqual(TOOLS["stockex_portfolio_risk"].run(config, {"as_of": self.day})["equity"], 500_000)
        decided = TOOLS["stockex_decide"].run(config, {"as_of": self.day})
        self.assertAlmostEqual(decided["inputs"]["account_drawdown"], 1 - 500 / 520)
        self.settings(folder, account_as_of="2020-01-01")
        stale = workspace_config(folder)
        self.assertEqual((stale["cash"], stale["holdings"], stale["account_drawdown"]), (None, None, None))

    def test_cli(self):
        def run(*argv):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                return cli.main([str(a) for a in argv]), out.getvalue(), err.getvalue()
        folder = self.root / "cli"
        self.assertEqual(run("daily", folder)[0], 2)
        self.assertEqual(run("daily", folder, "--init")[0], 0)
        code, out, _ = run("daily", folder)
        self.assertEqual((code, json.loads(out)["blocked_by"]), (3, "NO_DATA"))
        self.assertEqual(run("mcp", "--workspace", folder, "--cash", 5)[0], 2)


if __name__ == "__main__":
    unittest.main()

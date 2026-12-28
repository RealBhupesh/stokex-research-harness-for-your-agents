import contextlib
import io
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import market_fixtures as fx
from stockex import __version__
from stockex.agents.mcp_server import LEGACY, MAX_LINE_BYTES, MODERN, Server, serve
from stockex.agents.tools import TOOLS, ServerConfig, validate
from stockex.market.importers import import_market_batch
from stockex.market.queries import trading_dates
from stockex.market.schema import open_market_db, open_market_db_readonly
from stockex.signals.scan import scan
from stockex.store.database import PointInTimeStore

ROOT = pathlib.Path(__file__).resolve().parents[1]
META = {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {}}


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = pathlib.Path(directory.name)
        cls.market = cls.root / "secret-folder-name.sqlite3"
        with contextlib.closing(open_market_db(cls.market)) as db:
            import_market_batch(db, fx.generate_market(cls.root, symbols=12, days=220, fo_symbols=2, seed=5))
            cls.day = trading_dates(db, "2000-01-01", "2100-01-01")[-1]
        cls.evidence = cls.root / "evidence.sqlite3"
        PointInTimeStore.open(cls.evidence).close()
        cls.server = Server(ServerConfig(market_db=cls.market, evidence_db=cls.evidence))

    def send(self, method, params=None, *, server=None, identifier=1, modern=True):
        params = dict(params or {})
        if modern:
            params["_meta"] = META
        line = json.dumps({"jsonrpc": "2.0", "id": identifier, "method": method, "params": params}).encode()
        raw = (server or self.server).handle_line(line)
        self.assertEqual(raw.count(b"\n"), 1)
        response = json.loads(raw)
        self.assertEqual(response["id"], identifier)
        return response

    def call(self, name, arguments=None, **kwargs):
        return self.send("tools/call", {"name": name, "arguments": arguments or {}}, **kwargs)["result"]

    def test_modern_discovery_and_listing(self):
        found = self.send("server/discover")["result"]
        self.assertEqual((found["resultType"], found["supportedVersions"]), ("complete", [MODERN]))
        self.assertEqual(found["_meta"]["io.modelcontextprotocol/serverInfo"]["version"], __version__)
        listed = self.send("tools/list")["result"]
        self.assertEqual([t["name"] for t in listed["tools"]], list(TOOLS))
        for tool in listed["tools"]:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
            self.assertFalse(set(tool["inputSchema"]["properties"]) & {"path", "file", "database", "url", "sql", "query"})

    def test_legacy_handshake(self):
        for version in LEGACY:
            result = self.send("initialize", {"protocolVersion": version, "capabilities": {}}, modern=False)["result"]
            self.assertEqual(result["protocolVersion"], version)
        future = self.send("initialize", {"protocolVersion": "2031-01-01"}, modern=False)["result"]
        self.assertEqual(future["protocolVersion"], LEGACY[0])
        self.assertEqual(self.send("ping", modern=False)["result"], {})
        self.assertNotIn("resultType", self.send("tools/list", modern=False)["result"])
        self.assertIsNone(self.server.handle_line(b'{"jsonrpc":"2.0","method":"notifications/initialized"}'))

    def test_protocol_errors(self):
        bad_version = self.send("tools/list", {"_meta": {**META, "io.modelcontextprotocol/protocolVersion": "1900-01-01"}},
                                modern=False)
        self.assertEqual(bad_version["error"]["code"], -32022)
        self.assertEqual(bad_version["error"]["data"], {"supported": [MODERN], "requested": "1900-01-01"})
        missing = self.send("tools/list", {"_meta": {"io.modelcontextprotocol/protocolVersion": MODERN}}, modern=False)
        self.assertEqual(missing["error"]["code"], -32602)
        self.assertEqual(self.send("resources/list")["error"]["code"], -32601)
        self.assertEqual(self.send("tools/call", {"name": "rm_rf"})["error"]["code"], -32602)
        self.assertEqual(self.send("tools/call", {"name": ["stockex_scan"]})["error"]["code"], -32602)
        for line, code in ((b"{", -32700), (b"[]", -32600), (b'{"jsonrpc":"2.0","id":1}', -32600),
                           (b'{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}', -32700), (b"\xff\xfe", -32700),
                           (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', -32600), (b"[" * 100_000, -32700),
                           (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}', -32602)):
            with self.subTest(line=line[:40]):
                self.assertEqual(json.loads(self.server.handle_line(line))["error"]["code"], code)

    def test_market_tools_answer(self):
        for name, arguments in (("stockex_market_status", {}), ("stockex_market_health", {"as_of": self.day}),
                                ("stockex_scan", {"as_of": self.day, "top": 2}),
                                ("stockex_decide", {"as_of": self.day}), ("stockex_journal_report", {}),
                                ("stockex_list_setups", {}), ("stockex_trade_costs", {"price": 100, "shares": 10})):
            with self.subTest(tool=name):
                result = self.call(name, arguments)
                self.assertFalse(result["isError"], result)
                self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
        # No scorecard was configured, so nothing can be ENTER.
        self.assertEqual(self.call("stockex_decide", {"as_of": self.day})["structuredContent"]["counts"]["ENTER"], 0)
        history = self.call("stockex_price_history", {"symbol": "sym03", "as_of": self.day, "sessions": 5})
        self.assertEqual(len(history["structuredContent"]["rows"]), 5)

    def test_sizes_come_from_the_configured_account(self):
        def shares(config):
            result = self.call("stockex_scan", {"as_of": day, "top": 10}, server=Server(config))
            return [c["plan"]["shares"] for c in result["structuredContent"]["candidates"]]
        with contextlib.closing(open_market_db_readonly(self.market)) as db:
            day = next(d for d in reversed(trading_dates(db, "2000-01-01", "2100-01-01"))
                       if scan(db, d, top=10, risk_params={"capital": 50_000.0})["candidates"])
        unsized = shares(ServerConfig(market_db=self.market))
        self.assertTrue(unsized)
        self.assertEqual(set(unsized), {None})
        with contextlib.closing(open_market_db_readonly(self.market)) as db:
            for cash in (50_000.0, 1_000_000.0):
                expected = scan(db, day, top=10, risk_params={"capital": cash})["candidates"]
                self.assertEqual(shares(ServerConfig(market_db=self.market, cash=cash)),
                                 [c["plan"]["shares"] for c in expected])
        blockers = self.call("stockex_decide", {"as_of": day})["structuredContent"]["decisions"][0]["blockers"]
        self.assertTrue(any("ACCOUNT: Not supplied" in b for b in blockers))

    def test_tool_failures_are_reported_without_paths(self):
        cases = [("stockex_scan", {}), ("stockex_scan", {"as_of": "2026-13-45"}), ("stockex_scan", {"as_of": self.day, "top": 0}),
                 ("stockex_scan", {"as_of": self.day, "top": True}), ("stockex_scan", {"as_of": self.day, "db": "/etc/passwd"}),
                 ("stockex_scan", {"as_of": self.day + "\n"}), ("stockex_price_history", {"symbol": "X' OR 1=1", "as_of": self.day}),
                 ("stockex_price_history", {"symbol": "NOSUCH", "as_of": self.day}),
                 ("stockex_portfolio_risk", {"as_of": self.day}),
                 ("stockex_evidence_packet", {"security_id": "X", "cutoff": "yesterday"}),
                 ("stockex_trade_costs", {"price": 1e308, "shares": 1})]
        gone = Server(ServerConfig(market_db=self.root / "secret-gone.sqlite3", scorecard=self.market))
        swapped = Server(ServerConfig(market_db=self.evidence, scorecard=self.root / "secret.json"))
        (self.root / "secret.json").write_text("{}")
        with contextlib.redirect_stderr(io.StringIO()):
            results = [self.call(name, arguments) for name, arguments in cases]
            results += [self.call("stockex_market_status", server=s) for s in (gone, swapped)]
            results.append(self.call("stockex_scan", {"as_of": self.day}, server=Server(
                ServerConfig(market_db=self.market, scorecard=self.root / "secret.json"))))
        for result in results:
            self.assertTrue(result["isError"], result)
            self.assertNotIn("secret", result["content"][0]["text"])
            self.assertNotIn(str(self.root), result["content"][0]["text"])

    def test_databases_are_opened_read_only(self):
        with contextlib.closing(open_market_db_readonly(self.market)) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM bars")
        with PointInTimeStore.open_readonly(self.evidence) as store:
            with self.assertRaises(sqlite3.OperationalError):
                store.connection.execute("CREATE TABLE x (y)")

    def test_oversized_lines_are_refused_and_the_stream_recovers(self):
        ping = b'{"jsonrpc":"2.0","id":7,"method":"ping"}\n'
        reader = io.BytesIO(b"x" * (MAX_LINE_BYTES + 100) + b"\n\n" + ping)
        writer = io.BytesIO()
        serve(ServerConfig(), reader, writer)
        first, second = map(json.loads, writer.getvalue().splitlines())
        self.assertEqual((first["error"]["code"], second), (-32600, {"jsonrpc": "2.0", "id": 7, "result": {}}))

    def test_cli_process_speaks_only_protocol_on_stdout(self):
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": "stockex_market_health", "arguments": {"as_of": self.day}, "_meta": META}}]
        done = subprocess.run([sys.executable, "-m", "stockex.cli", "mcp", "--market-db", str(self.market)],
                              input="".join(json.dumps(m) + "\n" for m in lines), capture_output=True, text=True,
                              cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(json.loads(done.stdout)["result"]["structuredContent"]["status"], "PASS")

    def test_validator_rejects_wrong_types(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}, "s": {"type": "string", "enum": ["a"]}}}
        validate(schema, {"n": 1, "s": "a"})
        for value in ([], {"n": 1.0}, {"n": True}, {"n": "1"}, {"s": "b"}, {"other": 1}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate(schema, value)


if __name__ == "__main__":
    unittest.main()

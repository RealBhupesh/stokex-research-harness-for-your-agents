import contextlib
import io
import json
import pathlib
import re
import shlex
import tempfile
import unittest
from stockex import __version__, cli


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _is_runtime_output(path):
    relative_parts = path.relative_to(ROOT).parts
    return (
        path.suffix in {".sqlite", ".sqlite3", ".db"}
        or (path.name.startswith("evidence-packet-") and path.suffix == ".json")
        or (path.name.startswith("scorecard") and path.suffix == ".json")
        or "stockex-output" in relative_parts
    )


def shipped_files():
    ignored_parts = {".git", ".worktrees", ".superpowers", "__pycache__", ".venv", "build", "dist"}
    return {
        path.relative_to(ROOT).as_posix()
        for path in ROOT.rglob("*")
        if path.is_file()
        and not any(part in ignored_parts for part in path.relative_to(ROOT).parts)
        and not any(part.endswith(".egg-info") for part in path.relative_to(ROOT).parts)
        and path.suffix != ".pyc"
        and not _is_runtime_output(path)
    }


class ManifestTests(unittest.TestCase):
    def test_manifest_is_exact_and_versioned(self):
        manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], __version__)
        self.assertEqual(manifest["files"], sorted(set(manifest["files"])))
        self.assertEqual(set(manifest["files"]), shipped_files())

    def test_required_v4_files_exist(self):
        required = {
            "stockex/analytics/market_intelligence.py",
            "stockex/analytics/decision_packet.py",
            "stockex/analytics/forecasting.py",
            "stockex/analytics/portfolio_execution.py",
            "stockex/analytics/calibration.py",
            "schema/decision-packet.schema.json",
            "skills/india-equity-market-intelligence/SKILL.md",
            "skills/india-equity-evidence-room/SKILL.md",
            "skills/india-equity-variant-perception/SKILL.md",
            "skills/india-equity-investment-committee/SKILL.md",
            "skills/india-equity-thesis-monitor/SKILL.md",
            "stockex/__init__.py",
            "stockex/cli.py",
            "stockex/store/__init__.py",
            "stockex/store/database.py",
            "stockex/store/importer.py",
            "stockex/store/records.py",
            "stockex/store/schema.py",
            "stockex/market/__init__.py",
            "stockex/market/importers.py",
            "stockex/market/queries.py",
            "stockex/market/schema.py",
            "stockex/signals/__init__.py",
            "stockex/signals/fo.py",
            "stockex/signals/indicators.py",
            "stockex/signals/regime.py",
            "stockex/signals/risk_plan.py",
            "stockex/signals/scan.py",
            "stockex/signals/setups.py",
            "stockex/backtest/__init__.py",
            "stockex/backtest/engine.py",
            "stockex/backtest/scorecard.py",
            "skills/india-momentum-trading/SKILL.md",
            "references/analyst-playbook.md",
            "references/short-term-playbook.md",
            "references/india-market-calendar.md",
            "references/sector-kpis.md",
            "templates/trade-ideas.md",
            "tests/test_market_import.py",
            "tests/test_market_cli.py",
            "tests/test_signals.py",
            "tests/test_backtest.py",
            "stockex/deals/__init__.py",
            "stockex/deals/analysis.py",
            "stockex/deals/case.py",
            "stockex/deals/charts.py",
            "docs/project-overview.md",
            "stockex/deals/formula_eval.py",
            "stockex/deals/lbo.py",
            "stockex/deals/memo.py",
            "stockex/deals/statements.py",
            "stockex/deals/store_link.py",
            "stockex/deals/valuation.py",
            "stockex/deals/workbook.py",
            "stockex/deals/xlsx.py",
            "skills/india-private-equity-deal/SKILL.md",
            "references/deal-modeling.md",
            "examples/deals/project-saffron.json",
            "examples/deals/project-saffron/model.xlsx",
            "examples/deals/project-saffron/ic-memo.md",
            "examples/deals/project-saffron/ic-memo.html",
            "examples/deals/project-saffron/results.json",
            "tests/test_deals_engine.py",
            "tests/test_deals_workbook.py",
            "tests/test_deals_cli.py",
            "stockex/market/corporate.py",
            "stockex/backtest/statistics.py",
            "stockex/backtest/journal.py",
            "stockex/signals/meta_model.py",
            "stockex/jev/announcements.py",
            "references/accuracy-controls.md",
            "tests/test_corporate_actions.py",
            "tests/test_statistics.py",
            "tests/test_journal.py",
            "tests/test_meta_model.py",
            "tests/test_scan_context.py",
            "stockex/jev/cache.py",
            "stockex/jev/candidates.py",
            "stockex/jev/calibration.py",
            "references/jev-meta-labeling.md",
            "tests/test_jev_calibration.py",
            "tests/test_jev_candidates.py",
            "tests/test_jev_model.py",
            "stockex/jev/__init__.py",
            "stockex/jev/client.py",
            "stockex/jev/triage.py",
            "references/jev-triage.md",
            "tests/test_jev_client.py",
            "tests/test_jev_triage.py",
            "tests/test_store_cli.py",
            "tests/test_store_database.py",
            "tests/test_store_queries.py",
            "tests/test_store_records.py",
            "tests/test_store_schema.py",
        }
        self.assertTrue(required <= shipped_files())

    def test_runtime_outputs_are_ignored(self):
        ignored = {
            line.strip()
            for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertTrue(
            {
                "*.sqlite",
                "*.sqlite3",
                "*.db",
                "evidence-packet-*.json",
                "stockex-output/",
                ".superpowers/",
                "scorecard*.json",
            } <= ignored
        )

    def test_shipped_files_excludes_runtime_outputs(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="runtime-output-test-") as temporary:
            temporary_root = pathlib.Path(temporary)
            runtime_files = [
                temporary_root / "research.sqlite",
                temporary_root / "research.sqlite3",
                temporary_root / "research.db",
                temporary_root / "evidence-packet-test.json",
                temporary_root / "stockex-output" / "results.json",
            ]
            for runtime_file in runtime_files:
                runtime_file.parent.mkdir(parents=True, exist_ok=True)
                runtime_file.touch()
            retained_file = temporary_root / "keep.txt"
            retained_file.touch()

            shipped = shipped_files()

        self.assertTrue(retained_file.relative_to(ROOT).as_posix() in shipped)
        self.assertTrue(
            all(runtime_file.relative_to(ROOT).as_posix() not in shipped for runtime_file in runtime_files)
        )


class DocumentedCommandTests(unittest.TestCase):
    def test_every_documented_command_parses(self):
        parser = cli._parser()
        checked, broken = 0, []
        for document in ROOT.rglob("*.md"):
            if ".git" in document.relative_to(ROOT).parts:
                continue
            for block in re.findall(r"```(?:bash|text)\n(.*?)```", document.read_text(encoding="utf-8"), re.DOTALL):
                for line in block.replace("\\\n", " ").splitlines():
                    match = re.match(r"\s*(?:\S*bin/)?(?:python3? -m stockex\.cli|stockex) (?!--help)(.+)", line)
                    if not match:
                        continue
                    words = shlex.split(re.sub(r"\[(--[^\]]+)\]", r"\1", match[1]).split(">")[0], comments=True)
                    # Placeholders stand for values of the right type.
                    words = ["2026-01-01" if w in {"D1", "D2", "YYYY-MM-DD"} else "1" if w == "N" else w for w in words]
                    checked += 1
                    try:
                        with contextlib.redirect_stderr(io.StringIO()):
                            parser.parse_args(words)
                    except (SystemExit, ValueError) as error:
                        broken.append(f"{document.relative_to(ROOT)}: {line.strip()} -> {error}")
        self.assertEqual(broken, [])
        self.assertGreater(checked, 30)


class MarkdownIntegrityTests(unittest.TestCase):
    def test_relative_markdown_links_resolve(self):
        pattern = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
        missing = []
        for document in ROOT.rglob("*.md"):
            if any(part in {".git", ".worktrees"} for part in document.relative_to(ROOT).parts):
                continue
            for target in pattern.findall(document.read_text(encoding="utf-8")):
                clean = target.split("#", 1)[0].strip()
                if not clean or clean.startswith(("http://", "https://", "mailto:", "sandbox:")):
                    continue
                if not (document.parent / clean).resolve().exists():
                    missing.append(f"{document.relative_to(ROOT)} -> {clean}")
        self.assertEqual(missing, [])

    def test_every_skill_has_name_and_description(self):
        failures = []
        skill_files = [ROOT / "SKILL.md", *sorted((ROOT / "skills").glob("*/SKILL.md"))]
        for skill_file in skill_files:
            text = skill_file.read_text(encoding="utf-8")
            if not text.startswith("---\n") or "\nname:" not in text or "\ndescription:" not in text:
                failures.append(skill_file.relative_to(ROOT).as_posix())
        self.assertEqual(failures, [])
        self.assertEqual(len(skill_files), 14)


if __name__ == "__main__":
    unittest.main()

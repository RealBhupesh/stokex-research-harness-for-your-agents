"""Command-line interface for the offline point-in-time evidence store."""

import argparse
from dataclasses import asdict
from datetime import date
import json
import math
from pathlib import Path
import sqlite3
import sys

from .agents.committee import run_committee
from .agents.llm import DEFAULT_MODEL as COMMITTEE_MODEL, EFFORTS, ClaudeReviewer, LLMError
from .agents.mcp_server import serve
from .agents.tools import ServerConfig
from .backtest import build_scorecard, data_fingerprint, load_scorecard, run_backtest
from .backtest import journal
from .decision import decide, to_markdown as decision_markdown, verify_decision
from .deals import DealCaseError, build_deal
from .jev.announcements import classify_with_jev
from .jev.cache import JevCache
from .jev.client import DEFAULT_MODEL, JevClient, JevError
from .jev.triage import DEFAULT_CONFIDENCE_FLOOR, triage_packet
from .demo import run_demo
from .html_report import decision_html
from .market.costs import SCHEDULES, cost_report
from .market.importers import KINDS, MarketImportError, import_market_batch
from .market.events import load_events
from .market.health import market_health
from .operations import atomic_json, backup_database
from .portfolio import load_holdings, portfolio_risk
from .providers import ProviderError, sync_upstox
from .providers.upstox import strict_json
from .providers.reconcile import reconcile_provider
from .research_run import run_research, verify_research_bundle
from .market.queries import coverage
from .market.schema import open_market_db
from .signals.scan import scan, to_markdown
from .signals.setups import SETUPS
from .store.database import PointInTimeStore
from .store.importer import ImportFailure, import_jsonl
from .store.records import StoreValidationError
from .store.schema import current_schema_version

from .workspace import init_workspace, run_daily, workspace_config


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def _parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(prog="python -m stockex.cli")
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", help="initialize a SQLite evidence store")
    init.add_argument("database", type=Path)

    ingest = commands.add_parser("ingest", help="atomically ingest a JSONL file")
    ingest.add_argument("database", type=Path)
    ingest.add_argument("source", type=Path)

    as_of = commands.add_parser("as-of", help="query one observation at a cutoff")
    as_of.add_argument("database", type=Path)
    as_of.add_argument("security_id")
    as_of.add_argument("field")
    as_of.add_argument("--cutoff", required=True)

    universe = commands.add_parser("universe", help="reconstruct a universe at a cutoff")
    universe.add_argument("database", type=Path)
    universe.add_argument("universe_id")
    universe.add_argument("--cutoff", required=True)

    packet = commands.add_parser("packet", help="export an evidence packet at a cutoff")
    packet.add_argument("database", type=Path)
    packet.add_argument("security_id")
    packet.add_argument("--cutoff", required=True)
    packet.add_argument("--field", dest="fields", action="append")
    packet.add_argument("--fields", dest="field_list", nargs="+")

    integrity = commands.add_parser("integrity", help="check store integrity")
    integrity.add_argument("database", type=Path)

    backup = commands.add_parser("backup", help="create a verified SQLite snapshot without overwriting")
    backup.add_argument("database", type=Path)
    backup.add_argument("destination", type=Path)

    health = commands.add_parser("market-health", help="check data gates for a requested session")
    health.add_argument("database", type=Path)
    health.add_argument("--as-of", required=True)
    health.add_argument("--min-symbols", type=int, default=1)
    health.add_argument("--min-history", type=int, default=60)
    health.add_argument("--cutoff", help="knowledge timestamp, if research occurs after the session's EOD cutoff")

    research = commands.add_parser("research-synthesize", help="validate supplied specialist reviews and freeze an auditable bundle")
    research.add_argument("input", type=Path)
    research.add_argument("--out", required=True, type=Path)
    verify = commands.add_parser("research-verify", help="verify hashes and replay a research bundle")
    verify.add_argument("directory", type=Path)

    provider = commands.add_parser("provider-sync", help="read-only Upstox V3 daily candles with raw provenance")
    provider.add_argument("database", type=Path)
    provider.add_argument("manifest", type=Path, help="explicit symbol/ISIN and index instrument mappings")
    provider.add_argument("--from", dest="start", required=True)
    provider.add_argument("--to", dest="end", required=True)
    provider.add_argument("--raw-dir", required=True, type=Path)
    reconcile = commands.add_parser("provider-reconcile", help="compare retained provider candles to supplied raw NSE files")
    reconcile.add_argument("database", type=Path)
    reconcile.add_argument("reference_database", type=Path)
    reconcile.add_argument("--source-url", required=True)

    deal = commands.add_parser("deal-model", help="build the LBO / DCF / comps Excel model and IC memo for a deal case")
    deal.add_argument("case", type=Path, help="deal case JSON (see examples/deals/project-saffron.json)")
    deal.add_argument("--out", type=Path, required=True, help="directory for model.xlsx, ic-memo.md/.html, results.json")
    deal.add_argument("--from-store", dest="store", type=Path,
                      help="evidence store whose point-in-time observations replace the case historicals")
    deal.add_argument("--security", help="security_id in the evidence store (with --from-store)")
    deal.add_argument("--cutoff", help="research cutoff timestamp (with --from-store)")

    jev = commands.add_parser("jev-triage", help="advisory Jev triage of a cutoff evidence packet")
    jev.add_argument("database", type=Path)
    jev.add_argument("security_id")
    jev.add_argument("--cutoff", required=True)
    jev.add_argument("--excerpts", type=Path, help="JSONL of {source_id, text} excerpts")
    jev.add_argument("--confidence-floor", type=float, default=DEFAULT_CONFIDENCE_FLOOR)
    jev.add_argument("--model", default=DEFAULT_MODEL)

    market_import = commands.add_parser("market-import", help="import NSE end-of-day CSV files")
    market_import.add_argument("database", type=Path)
    market_import.add_argument("files", type=Path, nargs="+")
    market_import.add_argument("--kind", default="auto", choices=("auto", *KINDS))
    market_import.add_argument("--options", choices=("none", "near", "near2", "all"), default="near",
                               help="option rows to keep: none, nearest expiry (default), nearest two, or all")
    market_import.add_argument("--available-at", help="override publication timestamp for every row")
    market_import.add_argument("--index-name", help="index name for constituent lists (default: from file name)")

    market_status = commands.add_parser("market-status", help="report imported market-data coverage and gaps")
    market_status.add_argument("database", type=Path)

    classify = commands.add_parser("announcements-classify",
                                   help="let Jev classify announcements the keyword rules left as OTHER")
    classify.add_argument("database", type=Path)
    classify.add_argument("--jev-model", default=DEFAULT_MODEL)
    classify.add_argument("--min-confidence", type=float, default=0.6)
    classify.add_argument("--limit", type=int)

    scanner = commands.add_parser("scan", help="rank short-term setups with hard risk plans at a date")
    scanner.add_argument("database", type=Path)
    scanner.add_argument("--as-of", required=True, help="trade date YYYY-MM-DD (uses end-of-day data)")
    _strategy_arguments(scanner)
    scanner.add_argument("--scorecard", type=Path, help="scorecard JSON from the backtest command")
    scanner.add_argument("--top", type=int, default=10)
    scanner.add_argument("--format", choices=("json", "md"), default="json")
    scanner.add_argument("--journal", action="store_true",
                         help="record the ranked picks in the forward-test journal")
    scanner.add_argument("--strict-data", action="store_true", help="block scans that fail market-health")
    scanner.add_argument("--min-symbols", type=int, default=1)
    scanner.add_argument("--cutoff", help="explicit knowledge timestamp for delayed data; separate from the price session")

    decider = commands.add_parser("decide", help="gate every candidate into ENTER, WATCH or AVOID with sized orders")
    decider.add_argument("database", type=Path)
    decider.add_argument("--as-of", required=True, help="trade date YYYY-MM-DD (uses end-of-day data)")
    _strategy_arguments(decider)
    decider.add_argument("--scorecard", type=Path, help="scorecard JSON from the backtest command")
    _portfolio_arguments(decider)
    decider.add_argument("--account-drawdown", type=float,
                         help="current fall from peak equity as a fraction, e.g. 0.04, or 0 at a new high")
    decider.add_argument("--events-through", help="date through which the --events file lists every results date")
    decider.add_argument("--top", type=int, default=10)
    decider.add_argument("--min-symbols", type=int, default=1)
    decider.add_argument("--format", choices=("json", "md", "html"), default="json")
    decider.add_argument("--out", type=Path, help="also write the hash-stamped decision record here")
    decider.add_argument("--cutoff", help="explicit knowledge timestamp for delayed data")
    verify_decision_command = commands.add_parser("decision-verify", help="check a stored decision record's hash")
    verify_decision_command.add_argument("record", type=Path)

    book = commands.add_parser("portfolio-risk", help="concentration, open risk, VaR, stress and liquidity of holdings")
    book.add_argument("database", type=Path)
    book.add_argument("--as-of", required=True)
    _portfolio_arguments(book, required=True)
    book.add_argument("--cutoff", help="explicit knowledge timestamp for delayed data")

    costs = commands.add_parser("costs", help="itemised charges and break-even for one cash-equity trade")
    costs.add_argument("price", type=float)
    costs.add_argument("shares", type=int)
    costs.add_argument("--exit", dest="exit_price", type=float)
    costs.add_argument("--product", choices=sorted(SCHEDULES), default="delivery")
    costs.add_argument("--exchange", choices=("NSE", "BSE"), default="NSE")
    costs.add_argument("--sell-days", type=int, default=1, help="days on which you sell; each pays a DP charge")
    costs.add_argument("--dp-charge", type=float, help="your broker's depository charge per scrip per sell day")
    costs.add_argument("--spread-bps", type=float, default=0.0, help="assumed round-trip spread and slippage")

    daily = commands.add_parser("daily", help="the whole daily routine from one folder: import, score, decide, record")
    daily.add_argument("folder", type=Path)
    daily.add_argument("--init", action="store_true", help="create the folder and its settings, then stop")
    daily.add_argument("--backtest", action="store_true", help="first measure the setups again and replace scorecard.json")
    daily.add_argument("--as-of", help="decide on this session instead of the newest")

    demo = commands.add_parser("demo", help="run the short-term workflow on generated data, offline")
    demo.add_argument("--out", required=True, type=Path, help="new directory for the results")
    demo.add_argument("--seed", type=int, default=11)

    committee = commands.add_parser("committee", help="have Claude review frozen evidence as five specialists and a skeptic")
    committee.add_argument("input", type=Path, help="JSON with evidence_packet, or evidence (a store query)")
    committee.add_argument("--out", required=True, type=Path, help="new directory for the replayable bundle")
    committee.add_argument("--model", default=COMMITTEE_MODEL)
    committee.add_argument("--skeptic-model", help="use a different model for the skeptic")
    committee.add_argument("--effort", choices=EFFORTS, default="high")
    committee.add_argument("--max-tokens", type=int, default=32_000, help="output limit for each of the six calls")
    committee.add_argument("--dry-run", action="store_true", help="check the evidence without calling a model")

    mcp = commands.add_parser("mcp", help="serve read-only tools to an AI agent over MCP (stdio)")
    mcp.add_argument("--workspace", type=Path, help="serve a `stockex daily` folder; replaces every flag except --evidence-db")
    mcp.add_argument("--market-db", type=Path)
    mcp.add_argument("--evidence-db", type=Path)
    mcp.add_argument("--scorecard", type=Path)
    mcp.add_argument("--holdings", type=Path)
    mcp.add_argument("--cash", type=float)
    mcp.add_argument("--events", type=Path)
    mcp.add_argument("--events-through", help="date through which the --events file lists every results date")

    journal_update = commands.add_parser("journal-update", help="evaluate journal picks with newer data")
    journal_update.add_argument("database", type=Path)
    journal_update.add_argument("--as-of", required=True)

    journal_report = commands.add_parser("journal-report", help="live (forward-test) results per setup")
    journal_report.add_argument("database", type=Path)

    backtest = commands.add_parser("backtest", help="walk-forward backtest; writes a setup scorecard")
    backtest.add_argument("database", type=Path)
    backtest.add_argument("--from", dest="start", required=True)
    backtest.add_argument("--to", dest="end", required=True)
    _strategy_arguments(backtest)
    backtest.add_argument("--max-positions", type=int, default=5)
    backtest.add_argument("--out", type=Path, help="write the scorecard JSON here")
    backtest.add_argument("--trades", action="store_true", help="include every simulated trade in the output")
    backtest.add_argument("--jev-max-calls", type=int, default=2000,
                          help="cap on new (uncached) Jev calls in this run")
    return parser


def _strategy_arguments(command) -> None:
    command.add_argument("--setups", nargs="+", choices=sorted(SETUPS))
    command.add_argument("--capital", type=float)
    command.add_argument("--risk-per-trade", type=float, default=0.01)
    command.add_argument("--min-traded-value", type=float, help="minimum 20-day median traded value in rupees")
    command.add_argument("--min-reward-risk", type=float)
    command.add_argument("--cost-bps", type=float, help="round-trip cost estimate in basis points")
    command.add_argument("--events", type=Path, help="CSV of symbol,date,type catalysts (e.g. RESULTS)")
    command.add_argument("--jev", action="store_true",
                         help="judge candidates with Jev (needs TYPESAFE_API_KEY); see references/jev-meta-labeling.md")
    command.add_argument("--jev-model", default=DEFAULT_MODEL)


def _portfolio_arguments(command, *, required: bool = False) -> None:
    command.add_argument("--holdings", type=Path, required=required,
                         help="CSV with symbol, quantity, average_price and optional stop columns")
    command.add_argument("--cash", type=float, help="cash available, in rupees")
    command.add_argument("--limits", type=Path, help="JSON object overriding portfolio limits")


def _portfolio_inputs(args) -> dict:
    limits = strict_json(args.limits.read_bytes()) if args.limits else None
    if limits is not None and not isinstance(limits, dict):
        raise ValueError("--limits must contain a JSON object")
    return {"holdings": load_holdings(args.holdings) if args.holdings else None, "cash": args.cash, "limits": limits}


def _risk_params(args) -> dict:
    params = {"risk_per_trade": args.risk_per_trade}
    if not 0 < args.risk_per_trade <= 0.05:
        raise ValueError("--risk-per-trade must be in (0, 0.05]")
    for name, key in (("capital", "capital"), ("min_traded_value", "min_traded_value"),
                      ("min_reward_risk", "min_reward_risk"), ("cost_bps", "round_trip_cost_bps")):
        value = getattr(args, name)
        if value is not None:
            positive = name in {"capital", "min_traded_value", "min_reward_risk"}
            if not math.isfinite(value) or value < 0 or (positive and value == 0):
                raise ValueError(f"--{name.replace('_', '-')} must be finite and "
                                 + ("positive" if positive else "non-negative"))
            params[key] = value
    return params


def _events_through(args) -> str | None:
    if args.events_through is None:
        return None
    if args.events is None:
        raise ValueError("--events-through needs --events")
    return _check_date(args.events_through, "--events-through")


def _check_date(value: str, flag: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as error:
        raise ValueError(f"{flag} must be YYYY-MM-DD") from error


def jev_client_factory(model: str) -> JevClient:
    """Build the Jev client; tests replace this to avoid network calls."""
    return JevClient(model=model)


def reviewer_factory(**options) -> ClaudeReviewer:
    """Build the committee's Claude client; tests replace this to avoid network calls."""
    return ClaudeReviewer(**options)


def _read_excerpts(path: Path | None) -> dict[str, str]:
    if path is None:
        return {}
    excerpts: dict[str, str] = {}
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError as error:
                raise ValueError(f"{path}:{line_number}: invalid JSON: {error}") from error
            source_id, text = (item.get("source_id"), item.get("text")) if isinstance(item, dict) else (None, None)
            if not isinstance(source_id, str) or not source_id or not isinstance(text, str):
                raise ValueError(f"{path}:{line_number}: each line needs string source_id and text")
            if source_id in excerpts:
                raise ValueError(f"{path}:{line_number}: duplicate excerpt for {source_id}")
            excerpts[source_id] = text
    return excerpts


def _json_output(payload: object) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, allow_nan=False)


def _error_payload(code: str, message: str, **details: object) -> dict:
    payload = {"code": code, "message": message}
    payload.update(details)
    return payload


class _Rendered(str):
    """Printable text that keeps the report whose status sets the exit code."""

    def __new__(cls, text: str, report: dict):
        rendered = super().__new__(cls, text)
        rendered.report = report
        return rendered


def _run_mcp(args: argparse.Namespace) -> None:
    if args.workspace:
        if any(getattr(args, name) is not None for name in
               ("market_db", "scorecard", "holdings", "cash", "events", "events_through")):
            raise ValueError("--workspace already supplies the market, scorecard, holdings, cash and events")
        if args.evidence_db is not None and not args.evidence_db.is_file():
            raise ValueError(f"--evidence-db is not a file: {args.evidence_db}")
        serve(ServerConfig(evidence_db=args.evidence_db, **workspace_config(args.workspace)))
        return
    for name in ("market_db", "evidence_db", "scorecard", "holdings", "events"):
        path = getattr(args, name)
        if path is not None and not path.is_file():
            raise ValueError(f"--{name.replace('_', '-')} is not a file: {path}")
    if args.holdings and args.cash is None:
        raise ValueError("--cash is required with --holdings")
    if args.cash is not None and (not math.isfinite(args.cash) or args.cash < 0):
        raise ValueError("--cash must be a finite non-negative number")
    serve(ServerConfig(market_db=args.market_db, evidence_db=args.evidence_db, scorecard=args.scorecard,
                       holdings=args.holdings, cash=args.cash, events=load_events(args.events) if args.events else None,
                       events_through=_events_through(args)))


def _run_deal(args: argparse.Namespace) -> object:
    source = args.case
    if args.store is not None:
        if not args.security or not args.cutoff:
            raise ValueError("--from-store needs --security and --cutoff")
        from .deals.store_link import case_with_store_historicals
        with PointInTimeStore.open(args.store) as store:
            source, provenance = case_with_store_historicals(store, args.case, args.security, args.cutoff)
        result = build_deal(source, args.out)
        result["historicals_from_store"] = provenance
        return result
    return build_deal(source, args.out)


def _run(args: argparse.Namespace) -> object:
    if args.command == "research-synthesize":
        return run_research(args.input, args.out)
    if args.command == "research-verify":
        return verify_research_bundle(args.directory)
    if args.command == "backup":
        return backup_database(args.database, args.destination)
    if args.command == "demo":
        return run_demo(args.out, seed=args.seed)
    if args.command == "daily":
        if args.init:
            return init_workspace(args.folder)
        return run_daily(args.folder, as_of=_check_date(args.as_of, "--as-of") if args.as_of else None,
                         backtest=args.backtest)
    if args.command == "committee":
        def factory(model):
            return lambda: reviewer_factory(model=model, effort=args.effort, max_tokens=args.max_tokens)
        return run_committee(args.input, args.out, reviewer_factory=factory(args.model), dry_run=args.dry_run,
                             skeptic_factory=factory(args.skeptic_model) if args.skeptic_model else None)
    if args.command == "mcp":
        return _run_mcp(args)
    if args.command == "costs":
        return cost_report(args.price, args.shares, exit_price=args.exit_price, product=args.product,
                           exchange=args.exchange, sell_days=args.sell_days, dp_per_sell_day=args.dp_charge,
                           spread_bps=args.spread_bps)
    if args.command == "decision-verify":
        return verify_decision(strict_json(args.record.read_bytes()))
    if args.command == "deal-model":
        return _run_deal(args)
    if args.command == "init":
        with PointInTimeStore.open(args.database) as store:
            return {
                "database": str(args.database),
                "schema_version": current_schema_version(store.connection),
            }

    if args.command == "ingest":
        with PointInTimeStore.open(args.database) as store:
            return import_jsonl(store, args.source)

    if args.command in {"market-import", "provider-sync", "provider-reconcile", "market-status", "market-health", "scan", "decide",
                        "portfolio-risk", "backtest", "announcements-classify",
                        "journal-update", "journal-report"}:
        return _run_market(args)

    if not args.database.exists():
        # Read-only commands must not create and migrate an empty store at a typo.
        raise ValueError(f"Evidence database does not exist: {args.database}")
    with PointInTimeStore.open(args.database) as store:
        if args.command == "as-of":
            return store.observation_as_of(args.security_id, args.field, args.cutoff)
        if args.command == "universe":
            return store.universe_as_of(args.universe_id, args.cutoff)
        if args.command == "packet":
            fields = list(args.fields or [])
            fields.extend(args.field_list or [])
            return store.evidence_packet(args.security_id, args.cutoff, fields or None)
        if args.command == "integrity":
            return store.integrity_report()
        if args.command == "jev-triage":
            excerpts = _read_excerpts(args.excerpts)
            client = jev_client_factory(args.model)
            packet = store.evidence_packet(args.security_id, args.cutoff)
            return triage_packet(packet, excerpts, client, confidence_floor=args.confidence_floor)
    raise ValueError(f"Unknown command: {args.command}")


def _run_market(args: argparse.Namespace) -> object:
    if args.command not in {"market-import", "provider-sync"} and not args.database.is_file():
        raise ValueError(f"Database does not exist: {args.database}")
    connection = open_market_db(args.database)
    try:
        if args.command == "provider-reconcile":
            return reconcile_provider(connection, args.reference_database, args.source_url)
        if args.command == "provider-sync":
            manifest = strict_json(args.manifest.read_bytes())
            return sync_upstox(connection, manifest, _check_date(args.start, "--from"),
                               _check_date(args.end, "--to"), args.raw_dir)
        if args.command == "market-import":
            return import_market_batch(connection, args.files, kind=args.kind,
                                   option_expiries={"none": 0, "near": 1, "near2": 2, "all": None}[args.options],
                                   available_at=args.available_at, index_name=args.index_name)
        if args.command == "market-status":
            return coverage(connection)
        if args.command == "market-health":
            return market_health(connection, _check_date(args.as_of, "--as-of"),
                                 min_symbols=args.min_symbols, min_history=args.min_history, known_at=args.cutoff)
        if args.command == "journal-update":
            return journal.update_outcomes(connection, _check_date(args.as_of, "--as-of"))
        if args.command == "journal-report":
            return journal.report(connection)
        if args.command == "announcements-classify":
            return classify_with_jev(connection, jev_client_factory(args.jev_model),
                                     min_confidence=args.min_confidence, limit=args.limit)
        if args.command == "portfolio-risk":
            inputs = _portfolio_inputs(args)
            return portfolio_risk(connection, inputs["holdings"], _check_date(args.as_of, "--as-of"),
                                  cash=inputs["cash"] or 0.0, limits=inputs["limits"], known_at=args.cutoff)
        events = load_events(args.events)
        jev_client = jev_client_factory(args.jev_model) if args.jev else None
        jev_cache = JevCache(connection) if args.jev else None
        if args.command == "scan":
            as_of = _check_date(args.as_of, "--as-of")
            if args.top < 1:
                raise ValueError("--top must be positive")
            health = market_health(connection, as_of, min_symbols=args.min_symbols, min_history=61, known_at=args.cutoff) \
                if args.strict_data else None
            if health and health["status"] == "BLOCKED":
                return {"as_of": as_of, "status": "BLOCKED", "data_health": health,
                        "candidates": [], "candidates_total": 0, "journal_recorded": 0}
            scorecard = load_scorecard(args.scorecard) if args.scorecard else None
            report = scan(connection, as_of, setups=args.setups, risk_params=_risk_params(args),
                          scorecard=scorecard, events=events, top=args.top,
                          jev_client=jev_client, jev_cache=jev_cache,
                          live=journal.live_records(connection, through=args.as_of), known_at=args.cutoff)
            if args.journal:
                report["journal_recorded"] = journal.record_scan(connection, report)
            if health:
                report["data_health"] = health
            return to_markdown(report) if args.format == "md" else report
        if args.command == "decide":
            decision = decide(
                connection, _check_date(args.as_of, "--as-of"), setups=args.setups, risk_params=_risk_params(args),
                scorecard=load_scorecard(args.scorecard) if args.scorecard else None,
                events=events if args.events else None, top=args.top, min_symbols=args.min_symbols,
                account_drawdown=args.account_drawdown, events_through=_events_through(args),
                jev_client=jev_client, jev_cache=jev_cache,
                live=journal.live_records(connection, through=args.as_of), known_at=args.cutoff, **_portfolio_inputs(args))
            if args.out:
                atomic_json(args.out, decision)
            # Rendered text keeps the record, so a blocked run still exits 3.
            render = {"md": decision_markdown, "html": decision_html}.get(args.format)
            return _Rendered(render(decision), decision) if render else decision
        start, end = _check_date(args.start, "--from"), _check_date(args.end, "--to")
        if start > end:
            raise ValueError("--from must not be after --to")
        if args.max_positions < 1:
            raise ValueError("--max-positions must be positive")
        risk = _risk_params(args)
        result = run_backtest(connection, start, end, setups=args.setups, risk_params=risk, events=events,
                              capital=risk.pop("capital", None) or 1_000_000, max_positions=args.max_positions,
                              jev_client=jev_client, jev_cache=jev_cache,
                              jev_max_calls=None if args.jev_max_calls < 0 else args.jev_max_calls)
        scorecard = build_scorecard(result, data_fingerprint(connection, start, result["period"]["data_through"]))
        if args.out:
            atomic_json(args.out, scorecard)
        summary = {key: result[key] for key in
                   ("period", "capital", "max_positions", "overall", "setups", "t1_base_rates", "jev", "notes")}
        summary["portfolio"] = {k: v for k, v in result["portfolio"].items() if k != "equity_curve"}
        summary["scorecard_path"] = str(args.out) if args.out else None
        summary["setup_status"] = {name: entry["status"] for name, entry in scorecard["setups"].items()}
        if args.trades:
            summary["trades"] = result["trades"]
        return summary
    finally:
        connection.close()


def main(argv: list[str] | None = None) -> int:
    """Run one CLI command and return its process exit code."""
    try:
        args = _parser().parse_args(argv)
        output = _run(args)
        if output is None:
            return 0
        print(output if isinstance(output, str) else _json_output(output))
        report = getattr(output, "report", output)
        if isinstance(report, dict) and report.get("status") == "BLOCKED":
            return 3
        return 0
    except ImportFailure as error:
        print(_json_output(asdict(error)), file=sys.stderr)
    except MarketImportError as error:
        print(_json_output(asdict(error)), file=sys.stderr)
    except JevError as error:
        print(_json_output(_error_payload(error.code, error.message)), file=sys.stderr)
    except LLMError as error:
        print(_json_output(_error_payload(error.code, error.message)), file=sys.stderr)
    except ProviderError as error:
        print(_json_output(_error_payload(error.code, error.message)), file=sys.stderr)
    except DealCaseError as error:
        print(_json_output(_error_payload(error.code, error.message, path=error.path)), file=sys.stderr)
    except StoreValidationError as error:
        print(_json_output(_error_payload(error.code, error.message, path=error.path)), file=sys.stderr)
    except ValueError as error:
        message = str(error)
        if message.startswith("Existing database is not a SQLite file:"):
            code = "DATABASE_NOT_SQLITE"
        elif message.startswith("Evidence database does not exist:"):
            code = "DATABASE_NOT_FOUND"
        else:
            code = "ARGUMENT_INVALID"
        print(_json_output(_error_payload(code, message)), file=sys.stderr)
    except sqlite3.Error as error:
        print(_json_output(_error_payload("SQLITE_ERROR", str(error))), file=sys.stderr)
    except OSError as error:
        print(_json_output(_error_payload("FILESYSTEM_ERROR", str(error))), file=sys.stderr)
    except Exception as error:
        print(_json_output(_error_payload("CLI_ERROR", str(error))), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

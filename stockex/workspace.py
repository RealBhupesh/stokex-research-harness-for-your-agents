"""One private folder and one command for the daily short-term routine.

``run_daily`` imports whatever is new, scores earlier picks, decides on the latest
session, records the picks before their outcome is known and writes the results.
Anything missing or out of date is passed to the decision as missing, so it blocks
``ENTER`` instead of being guessed.
"""

from contextlib import closing
from datetime import date, timedelta
import json
import math
import os
from pathlib import Path

from .backtest import build_scorecard, data_fingerprint, journal, load_scorecard, run_backtest
from .decision import decide, surveillance_gate
from .html_report import decision_html
from .market.events import load_events
from .market.importers import import_market_batch
from .market.queries import trading_dates
from .market.schema import open_market_db, open_market_db_readonly
from .operations import atomic_json, atomic_text
from .portfolio import load_holdings, portfolio_risk
from .providers.upstox import strict_json
from .signals.risk_plan import DEFAULT_RISK_PARAMS
from .signals.scan import scan

SETTINGS = {
    "cash": None,                # rupees free to invest
    "peak_equity": None,         # highest cash + holdings value the account has reached
    "account_as_of": None,       # the day cash, peak_equity and holdings.csv were last checked
    "events_through": None,      # events.csv lists every results date up to this day
    "risk_per_trade": DEFAULT_RISK_PARAMS["risk_per_trade"],
    "min_symbols": 500,
    "top": 10,
    "limits": {},
}
# Long enough for a weekend and a holiday, short enough that a forgotten update is caught.
MAX_ACCOUNT_AGE_DAYS = 5
WARM_UP_SESSIONS = 61
# Sessions left between a scorecard's last signal and the decision, so its trades have closed.
SCORECARD_GAP_SESSIONS = 30
RECENT_DAYS = 45


def init_workspace(folder) -> dict:
    """Create the folder and its files. An existing file is never changed."""
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("downloads", "reports"):
        (folder / name).mkdir(exist_ok=True)
    created = []
    for name, text in (
        ("settings.json", json.dumps(SETTINGS, indent=2) + "\n"),
        ("holdings.csv", "symbol,quantity,average_price,stop\n"),
        ("events.csv", "symbol,date,type\n"),
        # Holdings and reports are private; keep the folder out of any surrounding repository.
        (".gitignore", "*\n"),
    ):
        try:
            with open(folder / name, "x", encoding="utf-8") as handle:
                handle.write(text)
            created.append(name)
        except FileExistsError:
            pass
    return {"status": "OK", "workspace": str(folder.resolve()), "created": created, "next": [
        "Put NSE end-of-day CSV files in downloads/",
        "Fill in settings.json, holdings.csv and events.csv",
        "Run `stockex daily` with --backtest once, then daily without it"]}


def load_settings(folder) -> dict:
    path = Path(folder) / "settings.json"
    if not path.is_file():
        raise ValueError("The folder has no settings.json; create it with `stockex daily FOLDER --init`")
    supplied = strict_json(path.read_bytes())
    if not isinstance(supplied, dict):
        raise ValueError("settings.json must contain a JSON object")
    unknown = sorted(set(supplied) - set(SETTINGS))
    if unknown:
        raise ValueError(f"settings.json has unknown keys: {', '.join(unknown)}")
    settings = {**SETTINGS, **supplied}
    for name in ("cash", "peak_equity", "risk_per_trade"):
        value = settings[name]
        if value is None and name != "risk_per_trade":
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
                or value < 0 or (value == 0 and name != "cash"):
            raise ValueError(f"settings.json: {name} must be a finite {'non-negative' if name == 'cash' else 'positive'} number")
    if settings["risk_per_trade"] > 0.05:
        raise ValueError("settings.json: risk_per_trade must be at most 0.05")
    for name in ("account_as_of", "events_through"):
        if settings[name] is not None:
            try:
                settings[name] = date.fromisoformat(settings[name]).isoformat()
            except (TypeError, ValueError) as error:
                raise ValueError(f"settings.json: {name} must be YYYY-MM-DD") from error
    for name in ("min_symbols", "top"):
        if isinstance(settings[name], bool) or not isinstance(settings[name], int) or settings[name] < 1:
            raise ValueError(f"settings.json: {name} must be a positive whole number")
    if not isinstance(settings["limits"], dict):
        raise ValueError("settings.json: limits must be an object")
    return settings


def account_state(connection, folder, settings: dict, as_of: str) -> tuple[dict, list[str]]:
    """What the decision may know about the account, and what the user must fix.

    Values that are missing or stale come back as ``None``.
    """
    folder, unknown = Path(folder), {"cash": None, "holdings": None, "account_drawdown": None, "equity": None}
    if settings["cash"] is None:
        return unknown, ["Set cash in settings.json"]
    checked = settings["account_as_of"]
    if checked is None:
        return unknown, ["Set account_as_of in settings.json to the day you last checked cash and holdings.csv"]
    age = (date.fromisoformat(as_of) - date.fromisoformat(checked)).days
    if age > MAX_ACCOUNT_AGE_DAYS:
        return unknown, [f"Cash and holdings were last checked {age} days before this session; update them and account_as_of"]
    path = folder / "holdings.csv"
    if not path.is_file():
        return unknown, ["holdings.csv is missing; a file with only its header row means no holdings"]
    holdings = load_holdings(path)
    state = {**unknown, "cash": float(settings["cash"]), "holdings": holdings}
    book = portfolio_risk(connection, holdings, as_of, cash=state["cash"])
    if book["status"] == "BLOCKED":
        return state, []  # The decision reports a blocked book itself.
    if not book["equity"]:
        return unknown, ["The account is empty: cash is 0 and there are no holdings"]
    state["equity"], peak = book["equity"], settings["peak_equity"]
    if peak is None:
        return state, ["Set peak_equity in settings.json, so the fall from it can be measured"]
    state["account_drawdown"] = max(0.0, 1 - book["equity"] / peak)
    return state, [f"The account is above peak_equity; raise it to {book['equity']:.0f}"] if book["equity"] > peak else []


def workspace_config(folder) -> dict:
    """Arguments for a read-only MCP server over this folder. A stale account is left out."""
    folder = Path(folder)
    settings, database = load_settings(folder), folder / "market.sqlite3"
    if not database.is_file():
        raise ValueError("The folder has no market data yet; run `stockex daily` first")
    with closing(open_market_db_readonly(database)) as db:
        latest = db.execute("SELECT MAX(trade_date) FROM bars").fetchone()[0]
        account = account_state(db, folder, settings, latest)[0] if latest else {"cash": None, "account_drawdown": None}
    events, card = folder / "events.csv", folder / "scorecard.json"
    return {"market_db": database, "scorecard": card if card.is_file() else None, "cash": account["cash"],
            "holdings": folder / "holdings.csv" if account["cash"] is not None else None,
            "events": load_events(events) if events.is_file() else None, "events_through": settings["events_through"],
            "account_drawdown": account["account_drawdown"]}


def data_checklist(connection, as_of: str) -> dict:
    """The newest date held for each kind of file, and recent weekdays with no prices at all."""
    def newest(query, *parameters):
        return connection.execute(query, parameters).fetchone()[0]

    first = newest("SELECT MIN(trade_date) FROM bars")
    start = max(first, (date.fromisoformat(as_of) - timedelta(days=RECENT_DAYS)).isoformat())
    sessions, day, missing = set(trading_dates(connection, start, as_of)), date.fromisoformat(start), []
    while day.isoformat() <= as_of:
        if day.weekday() < 5 and day.isoformat() not in sessions:
            missing.append(day.isoformat())
        day += timedelta(days=1)
    lists = dict(connection.execute("SELECT list_name, MAX(from_date) FROM restrictions GROUP BY list_name").fetchall())
    return {
        "newest": {
            "prices": newest("SELECT MAX(trade_date) FROM bars"),
            "delivery": newest("SELECT MAX(trade_date) FROM bars WHERE delivery_pct IS NOT NULL"),
            "index": newest("SELECT MAX(trade_date) FROM index_bars"),
            "futures_and_options": newest("SELECT MAX(trade_date) FROM fo_bars"),
            "deals": newest("SELECT MAX(deal_date) FROM deals"),
            "announcements": (newest("SELECT MAX(broadcast_at) FROM announcements") or "")[:10] or None,
            "asm_list": lists.get("ASM"), "gsm_list": lists.get("GSM"), "fo_ban_list": lists.get("FO_BAN"),
        },
        "weekdays_without_prices": missing,
    }


def _risk(settings: dict, equity: float | None) -> dict:
    return {"risk_per_trade": settings["risk_per_trade"], **({"capital": equity} if equity else {})}


def _measure(connection, folder: Path, as_of: str, settings: dict, equity: float | None, events: dict | None) -> str | None:
    """Backtest the period that ends well before ``as_of``. Returns why it could not run, if so."""
    sessions = trading_dates(connection, "0001-01-01", as_of)
    if len(sessions) < WARM_UP_SESSIONS + SCORECARD_GAP_SESSIONS + 20:
        return f"Not enough history to backtest: {len(sessions)} sessions held"
    if not equity:
        return "The backtest needs your account size; fix the account settings first"
    start, end = sessions[WARM_UP_SESSIONS], sessions[-SCORECARD_GAP_SESSIONS]
    result = run_backtest(connection, start, end, capital=equity, events=events,
                          risk_params={"risk_per_trade": settings["risk_per_trade"]})
    atomic_json(folder / "scorecard.json",
                build_scorecard(result, data_fingerprint(connection, start, result["period"]["data_through"])))
    return None


def run_daily(folder, *, as_of: str | None = None, backtest: bool = False, today: date | None = None) -> dict:
    folder, today = Path(folder), today or date.today()
    settings = load_settings(folder)
    files = sorted(p for p in (folder / "downloads").iterdir()
                   if p.is_file() and p.suffix.lower() == ".csv" and not p.name.startswith("."))
    todo = []
    with closing(open_market_db(folder / "market.sqlite3")) as db:
        imported = [entry for entry in import_market_batch(db, files) if entry["status"] == "imported"]
        latest = db.execute("SELECT MAX(trade_date) FROM bars").fetchone()[0]
        if latest is None:
            return {"status": "BLOCKED", "blocked_by": "NO_DATA", "to_do": ["Put NSE bhavcopy CSV files in downloads/"]}
        as_of = as_of or latest
        if (today - date.fromisoformat(as_of)).days > 4:
            todo.append(f"The session decided on, {as_of}, is {(today - date.fromisoformat(as_of)).days} days old; "
                        "add newer files")
        checklist = data_checklist(db, as_of)
        if checklist["weekdays_without_prices"]:
            todo.append("Check that these weekdays were exchange holidays, or add their files: "
                        + ", ".join(checklist["weekdays_without_prices"]))
        surveillance = surveillance_gate(db, as_of)
        if surveillance["status"] == "FAIL":
            todo.append(surveillance["detail"])
        outcomes = journal.update_outcomes(db, as_of)

        account, problems = account_state(db, folder, settings, as_of)
        todo += problems
        events = load_events(folder / "events.csv") if (folder / "events.csv").is_file() else None
        if settings["events_through"] is None:
            todo.append("Fill events.csv, then set events_through in settings.json to the last day it covers")
        if backtest:
            problem = _measure(db, folder, as_of, settings, account["equity"], events)
            todo += [problem] if problem else []
        card = folder / "scorecard.json"
        scorecard = load_scorecard(card) if card.is_file() else None
        if scorecard is None:
            todo.append("No scorecard yet, so no setup has evidence; run once with --backtest")
        live = journal.live_records(db, through=as_of)
        shared = {"risk_params": _risk(settings, account["equity"]), "scorecard": scorecard, "events": events,
                  "top": settings["top"], "live": live}
        decision = decide(db, as_of, cash=account["cash"], holdings=account["holdings"], limits=settings["limits"],
                          account_drawdown=account["account_drawdown"], events_through=settings["events_through"],
                          min_symbols=settings["min_symbols"], **shared)
        recorded = 0
        if decision["status"] != "BLOCKED":
            recorded = journal.record_scan(db, scan(db, as_of, **shared))
        forward = journal.report(db)

    reports = folder / "reports"
    # The hash in the name means a rerun with other inputs adds a record instead of replacing one.
    name = f"{as_of}-{decision['decision_sha256'][:8]}"
    atomic_json(reports / f"{name}.json", decision)
    page = decision_html(decision, to_do=todo)
    atomic_text(reports / f"{name}.html", page)
    atomic_text(folder / "latest.html", page)
    return {
        "status": decision["status"], **({"blocked_by": decision["blocked_by"]} if "blocked_by" in decision else {}),
        "as_of": as_of, "counts": decision["counts"],
        "enter": [{"symbol": d["symbol"], "setup": d["setup"], **d["order"]} for d in decision["decisions"]
                  if d["action"] == "ENTER"],
        "holdings": [{"symbol": h["symbol"], "action": h["action"]} for h in decision.get("holdings", [])
                     if h["action"] != "HOLD"],
        "to_do": todo, "files_imported": len(imported), "data": checklist, "earlier_picks": outcomes,
        "picks_recorded": recorded, "live_trades": forward["overall"]["trades"],
        "open": os.path.abspath(folder / "latest.html"), "record": os.path.abspath(reports / f"{name}.json"),
        "advisory": decision.get("advisory", "Research output, not investment advice, and no order is placed."),
    }

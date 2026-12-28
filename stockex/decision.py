"""One decision per candidate from every signal the harness has.

``decide`` runs the scanner, then puts each candidate through the same ordered
gates. Only a candidate that passes all of them is ``ENTER``; anything short of
that is ``WATCH`` with the reasons, and rule rejections are ``AVOID``. A missing
input fails its gate, so absent evidence can never produce an ``ENTER``.

The judges (Jev, TypeSafe AI's System One decision model, and the walk-forward
logistic model) are advisory until a scorecard has PROVEN them on out-of-sample
trades. No language model takes part.
"""

from datetime import date, timedelta
import hashlib

from .market.health import market_health
from .market.queries import cutoff, load_histories
from .portfolio import PortfolioBudget, validate_limits
from .portfolio.risk import assess_book, correlation, daily_returns, market_returns
from .signals.risk_plan import DEFAULT_RISK_PARAMS
from .signals.scan import _shift, scan
from .store.records import canonical_json

POLICY_VERSION = 1
MAX_SCORECARD_AGE_DAYS = 180
MAX_RESTRICTION_AGE_DAYS = 10
MIN_LIVE_TRADES = 20
# A scorecard only measures the trade it simulated; these define that trade.
PLAN_PARAMS = ("min_atr_stop", "max_atr_stop", "t1_r", "t2_r", "min_reward_risk", "round_trip_cost_bps",
               "fixed_exit_cost", "impact_coefficient_bps", "min_traded_value", "max_participation", "min_price")
EVENT_RISK_TYPES = ("RESULT", "EARNING", "BOARD")


def _gate(name: str, status: str, detail: str) -> dict:
    return {"gate": name, "status": status, "detail": detail}


def _evidence_gate(candidate: dict, scorecard_problem: str | None) -> dict:
    track = candidate["track_record"]
    if track["status"] == "NO_SCORECARD":
        return _gate("EVIDENCE", "FAIL", "No scorecard: this setup's edge has not been measured")
    if scorecard_problem:
        return _gate("EVIDENCE", "FAIL", scorecard_problem)
    if track["status"] != "PROVEN":
        return _gate("EVIDENCE", "FAIL", f"{candidate['setup']} is not PROVEN ({track.get('trades', 0)} trades, "
                                         f"{track.get('basis', 'overall')})")
    return _gate("EVIDENCE", "PASS", f"PROVEN on {track['trades']} trades ({track['basis']}): {track['expectancy_r']:+.2f}R "
                                     f"average, lower bound {track['expectancy_lower_bound']:+.2f}R")


def _scorecard_problem(scorecard: dict | None, as_of: str, risk: dict) -> str | None:
    if scorecard is None:
        return None
    age = (date.fromisoformat(as_of) - date.fromisoformat(scorecard["period"]["to"])).days
    if age > MAX_SCORECARD_AGE_DAYS:
        return f"The scorecard ended {age} days ago (limit {MAX_SCORECARD_AGE_DAYS}); run a new backtest"
    measured = scorecard.get("risk_params") or {}
    differing = [name for name in PLAN_PARAMS if measured.get(name) != risk.get(name)]
    if differing:
        return f"The scorecard measured different trade rules: {', '.join(differing)}"
    return None


def _live_gate(candidate: dict) -> dict:
    live = candidate["track_record"].get("live") or {}
    trades, expectancy = live.get("trades") or 0, live.get("expectancy_r")
    if trades < MIN_LIVE_TRADES:
        return _gate("LIVE_RECORD", "INFO", f"{trades} forward-test trades; {MIN_LIVE_TRADES} needed to judge")
    if expectancy is None or expectancy <= 0:
        return _gate("LIVE_RECORD", "FAIL", f"Forward test is losing: {expectancy or 0:+.2f}R over {trades} trades")
    return _gate("LIVE_RECORD", "PASS", f"Forward test {expectancy:+.2f}R over {trades} trades")


def _judges(candidate: dict, meta: dict | None) -> tuple[dict, list[dict]]:
    """The judge gate and a readable panel. Only the PROVEN judge that scan chose can decide."""
    panel = []
    for name, key in (("JEV", "jev"), ("MODEL", "model")):
        opinion = candidate.get(key)
        if opinion:
            panel.append({"judge": name, "status": opinion["status"], "proof": opinion["proof"],
                          "follow_through": opinion.get("follow_through"), "base_rate": opinion.get("base_rate"),
                          "effect": opinion["effect"]})
    chosen = (meta or {}).get("chosen")
    if not chosen:
        return _gate("JUDGES", "INFO", "No judge is PROVEN, so none can influence this decision" if panel
                     else "No judge was consulted"), panel
    decider = next((item for item in panel if item["judge"] == chosen), None)
    if decider is None or decider["status"] != "JUDGED":
        return _gate("JUDGES", "FAIL", f"{chosen} is PROVEN but gave no usable opinion"), panel
    if decider["base_rate"] is None:
        return _gate("JUDGES", "FAIL", f"{chosen} has no measured base rate for {candidate['setup']}"), panel
    return _gate("JUDGES", "PASS", f"{chosen} puts reaching T1 first at {decider['follow_through']:.0%} against a "
                                   f"{decider['base_rate']:.0%} base rate"), panel


def _event_gate(candidate: dict, events: dict | None, as_of: str) -> dict:
    if events is None:
        return _gate("EVENT_RISK", "FAIL", "No event calendar supplied; results dates in the holding period are unknown")
    # Sessions to calendar days, rounded up over weekends, plus two for a holiday.
    sessions = candidate["plan"]["time_stop_sessions"] + 1
    horizon = (date.fromisoformat(as_of) + timedelta(days=-(-sessions * 7 // 5) + 2)).isoformat()
    upcoming = sorted((day, kind) for day, kind in events.get(candidate["symbol"], {}).items()
                      if as_of < day <= horizon and any(word in kind.upper() for word in EVENT_RISK_TYPES))
    if upcoming:
        return _gate("EVENT_RISK", "FAIL", f"{upcoming[0][1]} on {upcoming[0][0]} falls inside the holding period")
    return _gate("EVENT_RISK", "PASS", f"No listed results or board meeting through {horizon}")


def _surveillance_gate(connection, as_of: str, known_at) -> dict:
    newest = connection.execute("SELECT MAX(available_at) FROM restrictions WHERE available_at <= ?",
                                (cutoff(as_of, known_at),)).fetchone()[0]
    if newest is None:
        return _gate("SURVEILLANCE", "FAIL", "No surveillance or ban lists imported; restricted stocks cannot be excluded")
    age = (date.fromisoformat(as_of) - date.fromisoformat(newest[:10])).days
    if age > MAX_RESTRICTION_AGE_DAYS:
        return _gate("SURVEILLANCE", "FAIL", f"Newest surveillance list is {age} days old (limit {MAX_RESTRICTION_AGE_DAYS})")
    return _gate("SURVEILLANCE", "PASS", f"Not on a blocked list; newest list is {max(age, 0)} days old")


def _crowding(connection, as_of, candidates, holdings_returns, known_at) -> dict:
    """Highest correlation of each candidate with the holdings and with better-ranked candidates."""
    symbols = [c["symbol"] for c in candidates]
    if not symbols:
        return {}
    dates, _ = market_returns(connection, as_of, known_at=known_at)
    histories = load_histories(connection, as_of, start=_shift(as_of, -420), symbols=symbols, known_at=known_at)
    own = {symbol: daily_returns(series, dates) for symbol, series in histories.items()}
    result = {}
    for candidate in candidates:
        mine = own.get(candidate["symbol"], {})
        others = [(correlation(mine, theirs), name) for name, theirs in holdings_returns.items()
                  if name != candidate["symbol"]]
        ranked = max(((value, name) for value, name in others if value is not None), default=(None, None))
        result[candidate["symbol"]] = {"correlation": ranked[0], "with": ranked[1], "returns": mine}
    return result


def decide(connection, as_of: str, *, scorecard: dict | None = None, holdings=None, cash: float | None = None,
           limits: dict | None = None, account_drawdown: float = 0.0, events: dict | None = None,
           risk_params: dict | None = None, setups=None, setup_params=None, top: int = 10, min_symbols: int = 1,
           jev_client=None, jev_cache=None, live: dict | None = None, known_at: str | None = None) -> dict:
    """Decide on every scanned candidate. ``holdings=None`` means an empty book."""
    as_of = date.fromisoformat(as_of).isoformat()
    limits = validate_limits(limits)
    if isinstance(account_drawdown, bool) or not 0 <= account_drawdown < 1:
        raise ValueError("account_drawdown must be a fraction in [0, 1)")
    risk = {**DEFAULT_RISK_PARAMS, **(risk_params or {})}
    header = {"policy_version": POLICY_VERSION, "as_of": as_of, "research_cutoff": cutoff(as_of, known_at)}
    blocked = {"status": "BLOCKED", "decisions": [], "counts": {"ENTER": 0, "WATCH": 0, "AVOID": 0}}

    # 61 sessions is the least history any setup reads.
    health = market_health(connection, as_of, min_symbols=min_symbols, min_history=61, known_at=known_at)
    if health["status"] == "BLOCKED":
        return _sealed({**header, **blocked, "blocked_by": "DATA_HEALTH", "data_health": health})

    book, holdings_returns = assess_book(connection, holdings or [], as_of, cash=cash or 0.0, limits=limits,
                                         known_at=known_at)
    if book["status"] == "BLOCKED":
        return _sealed({**header, **blocked, "blocked_by": "PORTFOLIO", "data_health": health, "portfolio": book})
    if holdings:
        if cash is None:
            raise ValueError("cash is required with holdings")
        equity, available = book["equity"], book["cash"]
    else:
        equity = available = risk["capital"] if cash is None else cash
    if not equity > 0:
        raise ValueError("Account equity must be positive")
    risk["capital"] = equity

    report = scan(connection, as_of, setups=setups, setup_params=setup_params, risk_params=risk, scorecard=scorecard,
                  events=events, top=top, jev_client=jev_client, jev_cache=jev_cache, live=live, known_at=known_at)
    budget = PortfolioBudget(
        equity=equity, cash=available, open_risk=book["open_risk"], positions=[p["symbol"] for p in book["positions"]],
        sector_values=_sector_values(book), limits=limits)
    opening = budget.snapshot()
    problem = _scorecard_problem(scorecard, as_of, risk)
    if scorecard is not None and (scorecard.get("setup_params") or {}) != (setup_params or {}):
        problem = problem or "The scorecard measured different setup thresholds"
    surveillance = _surveillance_gate(connection, as_of, known_at)
    crowding = _crowding(connection, as_of, report["candidates"], holdings_returns, known_at)
    entered_returns: dict = {}
    decisions = []
    for candidate in report["candidates"]:
        judge_gate, panel = _judges(candidate, report["meta"])
        catalyst = candidate["catalyst"]
        gates = [
            _evidence_gate(candidate, problem),
            _live_gate(candidate),
            judge_gate,
            _gate("REGIME", "FAIL", "Market regime is UNKNOWN") if report["regime"]["label"] == "UNKNOWN"
            else _gate("REGIME", "PASS", f"{report['regime']['label']}"
                       + (" (risk budget halved)" if report["regime"]["label"] == "RISK_OFF" else "")),
            _gate("CATALYST", "FAIL", f"{catalyst['type']} is unverified; check the exchange filing")
            if catalyst and not catalyst["verified"]
            else _gate("CATALYST", "PASS", f"{catalyst['type']} on {catalyst['date']}" if catalyst
                       else "Price and volume setup; no catalyst claimed"),
            _event_gate(candidate, events, as_of),
            surveillance,
            _gate("ACCOUNT", "FAIL", f"Account is down {account_drawdown:.1%} from its peak "
                                     f"(limit {limits['max_account_drawdown']:.0%})")
            if account_drawdown >= limits["max_account_drawdown"]
            else _gate("ACCOUNT", "PASS", f"Account drawdown {account_drawdown:.1%}"),
        ]
        size = None
        if any(gate["status"] == "FAIL" for gate in gates):
            gates.append(_gate("PORTFOLIO", "SKIPPED", "Not sized because another gate failed"))
        else:
            near = _nearest(crowding[candidate["symbol"]], entered_returns)
            if near[0] is not None and near[0] > limits["max_correlation"]:
                gates.append(_gate("PORTFOLIO", "FAIL", f"Moves with {near[1]} (correlation {near[0]:.2f}, "
                                                        f"limit {limits['max_correlation']:.2f})"))
            else:
                size = budget.approve(candidate["symbol"], candidate["sector"], candidate["plan"])
                gates.append(_gate("PORTFOLIO", "PASS" if size["approved"] else "FAIL",
                                   size["reason"] + (f" (bound by {size['binding']})" if size["binding"] else "")))
        failed = [gate for gate in gates if gate["status"] == "FAIL"]
        action = "WATCH" if failed else "ENTER"
        if action == "ENTER":
            entered_returns[candidate["symbol"]] = crowding[candidate["symbol"]]["returns"]
        plan = candidate["plan"]
        track = candidate["track_record"]
        decisions.append({
            "action": action, "symbol": candidate["symbol"], "setup": candidate["setup"],
            "setup_version": candidate["setup_version"], "rank": candidate["rank"], "sector": candidate["sector"],
            "score": candidate["score"]["total"],
            "order": None if action != "ENTER" else {
                "type": "BUY_STOP_NEXT_SESSION", "shares": size["shares"], "trigger": plan["entry"], "stop": plan["stop"],
                "t1": plan["t1"], "t2": plan["t2"], "cancel_if_open_at_or_above": plan["t1"],
                "time_stop_sessions": plan["time_stop_sessions"], "position_value": size["position_value"],
                "planned_loss": size["planned_loss"], "reward_risk_after_costs": plan["reward_risk_after_costs"],
                # The bound the setup was PROVEN on, in rupees at this size; not a forecast.
                "expectancy_lower_bound": round(track["expectancy_lower_bound"] * size["planned_loss"], 2),
            },
            "plan": plan, "catalyst": catalyst, "judges": panel, "track_record": track, "gates": gates,
            "blockers": [f"{gate['gate']}: {gate['detail']}" for gate in failed],
        })
    order = {"ENTER": 0, "WATCH": 1}
    decisions.sort(key=lambda d: (order[d["action"]], d["rank"]))
    return _sealed({
        **header, "status": "OK", "regime": report["regime"],
        "counts": {"ENTER": sum(d["action"] == "ENTER" for d in decisions),
                   "WATCH": sum(d["action"] == "WATCH" for d in decisions), "AVOID": len(report["rejected"])},
        "decisions": decisions,
        "avoided": [{"action": "AVOID", **item} for item in report["rejected"]],
        "holdings": [{key: p[key] for key in ("symbol", "action", "price", "stop", "stop_basis", "restrictions")}
                     for p in book["positions"]],
        "portfolio": book, "budget": {"before": opening, "after": budget.snapshot()},
        "judges": report["meta"], "data_health": health, "scan_notes": report["notes"],
        "inputs": {
            "scorecard_sha256": _sha256(scorecard) if scorecard is not None else None,
            "scorecard_data_sha256": (scorecard or {}).get("data_sha256"),
            "event_calendar_supplied": events is not None, "holdings_supplied": holdings is not None,
            "risk_params": report["risk_params"], "limits": limits, "account_drawdown": account_drawdown,
        },
        "advisory": "Research output, not investment advice, and no order is placed. ENTER means every gate passed on "
                    "the supplied data; the trade can still lose more than planned if price gaps through the stop.",
    })


def _nearest(crowding: dict, entered: dict) -> tuple[float | None, str | None]:
    best = (crowding["correlation"], crowding["with"])
    for name, returns in entered.items():
        value = correlation(crowding["returns"], returns)
        if value is not None and (best[0] is None or value > best[0]):
            best = (value, name)
    return best


def _sector_values(book: dict) -> dict:
    values: dict = {}
    for position in book["positions"]:
        if position["sector"] is not None:
            values[position["sector"]] = values.get(position["sector"], 0.0) + position["value"]
    return values


def _sha256(value) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _sealed(report: dict) -> dict:
    """Stamp the decision with a hash of its content, so a stored copy can be checked."""
    return {**report, "decision_sha256": _sha256(report)}


def verify_decision(report: dict) -> dict:
    """Recompute a stored decision's hash. This detects edits, not who made the record."""
    if not isinstance(report, dict) or not isinstance(report.get("decision_sha256"), str):
        raise ValueError("Not a STOCKEX decision record")
    body = {key: value for key, value in report.items() if key != "decision_sha256"}
    matches = _sha256(body) == report["decision_sha256"]
    return {"status": "OK" if matches else "BLOCKED", "decision_sha256": report["decision_sha256"], "matches": matches}


def to_markdown(report: dict) -> str:
    lines = [f"# Decisions as of {report['as_of']} (end of day)", ""]
    if report["status"] == "BLOCKED":
        lines += [f"**BLOCKED** by {report['blocked_by']}. No candidate was evaluated.", ""]
        source = report["data_health"] if report["blocked_by"] == "DATA_HEALTH" else report["portfolio"]
        lines += [f"- {item['code']}: {item['message']}" for item in source["issues"] if item["severity"] == "BLOCK"]
        return "\n".join(lines + [""])
    counts, after = report["counts"], report["budget"]["after"]
    lines += [
        f"- **{counts['ENTER']} enter, {counts['WATCH']} watch, {counts['AVOID']} avoid**",
        f"- Regime: {report['regime']['label']}. {'; '.join(report['regime']['reasons'])}",
        f"- Open risk if every entry fills: ₹{after['open_risk']:,.0f} ({after['open_risk_pct']:.2%} of equity)", "",
    ]
    entries = [d for d in report["decisions"] if d["action"] == "ENTER"]
    if entries:
        lines += ["## Enter", "", "| Symbol | Setup | Shares | Buy above | Stop | T1 | T2 | Planned loss | Evidence |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for d in entries:
            o = d["order"]
            lines.append(f"| {d['symbol']} | {d['setup']} | {o['shares']} | {o['trigger']:.2f} | {o['stop']:.2f} | "
                         f"{o['t1']:.2f} | {o['t2']:.2f} | ₹{o['planned_loss']:,.0f} | {d['gates'][0]['detail']} |")
        lines.append("")
    watched = [d for d in report["decisions"] if d["action"] == "WATCH"]
    if watched:
        lines += ["## Watch", ""]
        for d in watched:
            lines.append(f"- **{d['symbol']}** ({d['setup']}): {'; '.join(d['blockers'])}")
        lines.append("")
    if report["holdings"]:
        lines += ["## Holdings", ""]
        lines += [f"- {h['symbol']}: {h['action']} at {h['price']:.2f}, stop {h['stop']:.2f}"
                  + (" (assumed)" if h["stop_basis"] != "SUPPLIED" else "") for h in report["holdings"]]
        lines.append("")
    return "\n".join(lines + [f"_{report['advisory']}_", "", f"Decision `{report['decision_sha256'][:16]}`", ""])

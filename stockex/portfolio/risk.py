"""Book-level risk of current holdings from imported end-of-day data.

Every figure describes how today's quantities would have behaved over past
sessions. It is not a forecast, and a position with too little history is
listed rather than quietly dropped.
"""

from datetime import date
import math
import statistics

from ..market.queries import cutoff, index_closes, load_histories, restrictions_on, sector_map
from ..signals.regime import BENCHMARK_INDEX
from ..signals.scan import _shift
from .holdings import Holding
from .limits import validate_limits

RETURN_SESSIONS = 250
MIN_RETURN_SESSIONS = 60
CORRELATION_SESSIONS = 60
EXIT_PARTICIPATION = 0.10
ASSUMED_STOP_ATR = 3.0
MARKET_SHOCKS = (-0.05, -0.10, -0.20)


def daily_returns(series, benchmark_dates: list[str]) -> dict[str, float]:
    """Close-to-close returns between consecutive sessions the symbol traded."""
    closes = dict(zip(series.dates, series.close))
    return {day: closes[day] / closes[previous] - 1 for previous, day in zip(benchmark_dates, benchmark_dates[1:])
            if day in closes and previous in closes and closes[previous] > 0}


def correlation(a: dict, b: dict, *, sessions: int = CORRELATION_SESSIONS, minimum: int = 40) -> float | None:
    days = sorted(set(a) & set(b))[-sessions:]
    if len(days) < minimum:
        return None
    xs, ys = [a[d] for d in days], [b[d] for d in days]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx, syy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
    if sxx <= 1e-18 or syy <= 1e-18:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


def _beta(asset: dict, market: dict) -> float | None:
    days = sorted(set(asset) & set(market))
    if len(days) < MIN_RETURN_SESSIONS:
        return None
    ma, mm = sum(asset[d] for d in days) / len(days), sum(market[d] for d in days) / len(days)
    variance = sum((market[d] - mm) ** 2 for d in days)
    return None if variance <= 1e-18 else sum((asset[d] - ma) * (market[d] - mm) for d in days) / variance


def _tail(losses: list[float], confidence: float) -> tuple[float, float]:
    """Historical VaR and expected shortfall as positive loss fractions."""
    ordered = sorted(losses, reverse=True)
    count = max(1, math.ceil(len(ordered) * (1 - confidence) - 1e-9))
    return max(0.0, ordered[count - 1]), max(0.0, sum(ordered[:count]) / count)


def _atr(series, period: int = 14) -> float | None:
    if len(series) < period + 1:
        return None
    ranges = [max(series.high[i], series.close[i - 1]) - min(series.low[i], series.close[i - 1])
              for i in range(len(series) - period, len(series))]
    return sum(ranges) / period


def market_returns(connection, as_of: str, *, known_at: str | None = None) -> tuple[list[str], dict[str, float]]:
    closes = index_closes(connection, BENCHMARK_INDEX, as_of, known_at=known_at)
    dates = sorted(closes)[-(RETURN_SESSIONS + 1):]
    return dates, {day: closes[day] / closes[prev] - 1 for prev, day in zip(dates, dates[1:]) if closes[prev] > 0}


def portfolio_risk(connection, holdings: list[Holding], as_of: str, *, cash: float = 0.0,
                   limits: dict | None = None, known_at: str | None = None) -> dict:
    """Value, concentration, open risk, tail loss, stress and liquidity of a long-only book."""
    return assess_book(connection, holdings, as_of, cash=cash, limits=limits, known_at=known_at)[0]


def assess_book(connection, holdings: list[Holding], as_of: str, *, cash: float = 0.0,
                limits: dict | None = None, known_at: str | None = None) -> tuple[dict, dict]:
    """The risk report, and each holding's daily returns for correlation checks."""
    as_of = date.fromisoformat(as_of).isoformat()
    if isinstance(cash, bool) or not isinstance(cash, (int, float)) or not math.isfinite(cash) or cash < 0:
        raise ValueError("cash must be a finite non-negative number")
    limits = validate_limits(limits)
    issues: list[dict] = []

    def issue(code, severity, message, **details):
        issues.append({"code": code, "severity": severity, "message": message, **details})

    dates, market = market_returns(connection, as_of, known_at=known_at)
    if not dates or dates[-1] != as_of:
        issue("BENCHMARK_MISSING", "BLOCK", f"{BENCHMARK_INDEX} has no close for {as_of}")
    symbols = [holding.symbol for holding in holdings]
    histories = load_histories(connection, as_of, start=_shift(as_of, -420), symbols=symbols,
                               known_at=known_at) if symbols else {}
    sectors = sector_map(connection, as_of)
    restrictions = restrictions_on(connection, as_of, through=_shift(as_of, 4), known_at=known_at)
    unpriced = [h.symbol for h in holdings if h.symbol not in histories or histories[h.symbol].dates[-1] != as_of]
    if unpriced:
        issue("HOLDINGS_UNPRICED", "BLOCK", "Holdings without a close on the requested session", symbols=unpriced)

    positions, returns = [], {}
    for holding in holdings:
        if holding.symbol in unpriced:
            continue
        series = histories[holding.symbol]
        price, atr = series.close[-1], _atr(series)
        returns[holding.symbol] = daily_returns(series, dates)
        median_value = statistics.median(series.value[-20:]) if len(series) >= 20 else None
        stop, basis = holding.stop, "SUPPLIED"
        if stop is None:
            # No stop recorded: assume a wide one so the position still uses risk budget.
            stop, basis = (max(0.0, price - ASSUMED_STOP_ATR * atr), "ASSUMED_3_ATR") if atr else (0.0, "ASSUMED_TOTAL_LOSS")
        # Past its stop, a position is still exposed. Counting it as riskless would free budget for new trades.
        breached = price <= stop
        at_risk = (min(price, ASSUMED_STOP_ATR * atr) if atr else price) if breached else price - stop
        value = holding.quantity * price
        positions.append({
            "symbol": holding.symbol, "quantity": holding.quantity, "average_price": holding.average_price,
            "price": price, "value": round(value, 2), "unrealised_pnl": round(holding.quantity * (price - holding.average_price), 2),
            "sector": sectors.get(holding.symbol), "stop": round(stop, 2), "stop_basis": basis,
            "open_risk": round(holding.quantity * at_risk, 2),
            "open_risk_basis": "BREACHED_STOP_3_ATR" if breached and atr else "BREACHED_STOP_TOTAL_LOSS" if breached else basis,
            "beta": _beta(returns[holding.symbol], market),
            "days_to_exit": None if not median_value else round(value / (median_value * EXIT_PARTICIPATION), 2),
            "restrictions": restrictions.get(holding.symbol, []),
            "action": _holding_action(holding, price, restrictions.get(holding.symbol, [])),
        })
    invested = sum(p["value"] for p in positions)
    equity = invested + cash
    for position in positions:
        position["weight"] = round(position["value"] / equity, 4) if equity else None
        position["beta"] = None if position["beta"] is None else round(position["beta"], 3)
    sector_values: dict = {}
    for position in positions:
        name = position["sector"] or "UNKNOWN"
        sector_values[name] = sector_values.get(name, 0.0) + position["value"]
    open_risk = sum(p["open_risk"] for p in positions)
    if equity:
        if open_risk > limits["max_open_risk_pct"] * equity:
            issue("OPEN_RISK_HIGH", "WARN", "Open risk is above the limit", pct=round(open_risk / equity, 4))
        for position in positions:
            if position["value"] > limits["max_position_pct"] * equity:
                issue("POSITION_TOO_LARGE", "WARN", f"{position['symbol']} is above the position limit",
                      weight=position["weight"])
        for name, value in sector_values.items():
            if name != "UNKNOWN" and value > limits["max_sector_pct"] * equity:
                issue("SECTOR_TOO_LARGE", "WARN", f"{name} is above the sector limit", weight=round(value / equity, 4))
    if sector_values.get("UNKNOWN"):
        issue("SECTOR_UNKNOWN", "WARN", "Sector limits cannot see holdings without a sector",
              symbols=[p["symbol"] for p in positions if p["sector"] is None])
    breached = [p["symbol"] for p in positions if p["open_risk_basis"].startswith("BREACHED")]
    if breached:
        issue("STOP_BREACHED", "WARN", "The close is at or below the stop; open risk assumes a further 3 ATR fall",
              symbols=breached)
    no_stop = [p["symbol"] for p in positions if p["stop_basis"] != "SUPPLIED"]
    if no_stop:
        issue("STOP_NOT_SUPPLIED", "WARN", "Open risk uses an assumed stop for these holdings", symbols=no_stop)

    tail = _tail_report(positions, returns, dates, equity, issue)
    report = {
        "as_of": as_of, "research_cutoff": cutoff(as_of, known_at),
        "status": "BLOCKED" if any(i["severity"] == "BLOCK" for i in issues) else "PASS",
        "equity": round(equity, 2), "invested": round(invested, 2), "cash": round(cash, 2),
        "gross_exposure": round(invested / equity, 4) if equity else None,
        "open_risk": round(open_risk, 2), "open_risk_pct": round(open_risk / equity, 4) if equity else None,
        "effective_positions": round(1 / sum((p["value"] / invested) ** 2 for p in positions), 2) if invested else 0,
        "sectors": {name: round(value / equity, 4) for name, value in
                    sorted(sector_values.items(), key=lambda item: (-item[1], item[0]))} if equity else {},
        "positions": positions, "limits": limits, "issues": issues,
        "tail": tail,
        "correlation": _correlation_report(returns),
        "stress": _stress(positions, equity),
        "limitations": "Past sessions applied to today's quantities. Losses can exceed VaR, stops can gap, and "
                       "correlations rise in a sell-off.",
    }
    return report, returns


def _holding_action(holding: Holding, price: float, restrictions: list[str]) -> str:
    if holding.stop is not None and price <= holding.stop:
        return "EXIT_STOP_BREACHED"
    if restrictions:
        return "REVIEW_RESTRICTION"
    return "HOLD" if holding.stop is not None else "SET_STOP"


def _tail_report(positions, returns, dates, equity, issue) -> dict | None:
    if not positions or not equity:
        return None
    short = [p["symbol"] for p in positions if len(returns[p["symbol"]]) < MIN_RETURN_SESSIONS]
    if short:
        issue("RETURN_HISTORY_SHORT", "WARN", "Tail risk leaves out holdings with too little history", symbols=short)
    usable = [p for p in positions if p["symbol"] not in short]
    days = [day for day in dates[1:] if all(day in returns[p["symbol"]] for p in usable)]
    if not usable or len(days) < MIN_RETURN_SESSIONS:
        return None
    pnl = [sum(p["value"] * returns[p["symbol"]][day] for p in usable) / equity for day in days]
    var95, es95 = _tail([-x for x in pnl], 0.95)
    var99, es99 = _tail([-x for x in pnl], 0.99)
    mean = sum(pnl) / len(pnl)
    level = peak = 1.0
    drawdown = 0.0
    for value in pnl:
        level *= 1 + value
        peak = max(peak, level)
        drawdown = min(drawdown, level / peak - 1)
    worst = min(range(len(pnl)), key=pnl.__getitem__)
    return {
        "sessions": len(days), "covered_value_pct": round(sum(p["value"] for p in usable) / equity, 4),
        "daily_volatility": round(math.sqrt(sum((x - mean) ** 2 for x in pnl) / (len(pnl) - 1)), 5),
        "var_95_1d": round(var95, 5), "expected_shortfall_95_1d": round(es95, 5),
        "var_99_1d": round(var99, 5), "expected_shortfall_99_1d": round(es99, 5),
        "worst_day": {"date": days[worst], "return": round(pnl[worst], 5)},
        "max_drawdown": round(drawdown, 5),
    }


def _correlation_report(returns: dict) -> dict:
    names = sorted(returns)
    pairs = [(value, a, b) for n, a in enumerate(names) for b in names[n + 1:]
             if (value := correlation(returns[a], returns[b])) is not None]
    return {
        "average": round(sum(p[0] for p in pairs) / len(pairs), 3) if pairs else None,
        "highest": [{"pair": [a, b], "correlation": round(value, 3)} for value, a, b in sorted(pairs, reverse=True)[:5]],
        "sessions": CORRELATION_SESSIONS,
    }


def _stress(positions, equity) -> list[dict]:
    if not positions or not equity:
        return []
    known = [p for p in positions if p["beta"] is not None]
    # A holding with no measurable beta is stressed as if it moved one-for-one with the index.
    beta_value = sum(p["value"] * (p["beta"] if p["beta"] is not None else 1.0) for p in positions)
    rows = [{"scenario": f"Nifty {shock:.0%}, holdings move by beta", "loss": round(-shock * beta_value, 2),
             "loss_pct": round(-shock * beta_value / equity, 4), "beta_estimated_for": len(known)}
            for shock in MARKET_SHOCKS]
    biggest = max(positions, key=lambda p: p["value"])
    rows.append({"scenario": f"{biggest['symbol']} gaps down 20%", "loss": round(0.2 * biggest["value"], 2),
                 "loss_pct": round(0.2 * biggest["value"] / equity, 4)})
    return rows

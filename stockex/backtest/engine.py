"""Walk-forward backtest of the scanner on imported end-of-day data.

For each trading day D the scanner sees bars up to D only. An order is valid
for the next session: it fills at the open if the open gaps through the
trigger, at the trigger if the day's high reaches it, and otherwise expires.
Exits are checked conservatively on daily bars: a gap below the stop exits at
the open, and when a bar touches both the stop and a target, the stop wins.

A stock that stops trading while the market goes on closes as
``STOPPED_TRADING`` and counts in every statistic. Only trades still open when
the market data itself ends are left out.
"""

from bisect import bisect_right
from collections import defaultdict
import math

from ..jev.calibration import evaluate_jev
from ..jev.candidates import CANDIDATE_QUESTION_BANK_VERSION, JudgeBudget, candidate_state, judge_state
from ..market.corporate import adjustment_factor
from ..market.queries import cutoff, index_closes, load_histories, restrictions_on, trading_dates
from ..signals.indicators import Features
from ..signals.regime import BENCHMARK_INDEX
from ..signals.risk_plan import DEFAULT_RISK_PARAMS
from ..signals.meta_model import MODEL_FEATURE_VERSION, LogisticModel, WalkForwardModel, feature_vector
from ..signals.scan import _shift, evaluate_day, prepare_universe
from ..signals.setups import SETUPS
from .replay import build_replay


# Missing this many market sessions in a row means the stock stopped trading.
STOPPED_AFTER_SESSIONS = 5


def simulate_trade(series, signal_index: int, plan: dict, *, cost_bps: float,
                   sessions: list[str] | None = None) -> dict | None:
    """Simulate one planned trade from the session after ``signal_index``.

    ``sessions`` is the market's sorted trading calendar up to the same cutoff
    as ``series``. Without it, the stock's own bars are taken as the calendar.
    """
    fill_index = signal_index + 1
    if sessions is not None:
        following = bisect_right(sessions, series.dates[signal_index])
        if following >= len(sessions):
            return None
        if fill_index >= len(series) or series.dates[fill_index] != sessions[following]:
            return {"filled": False, "signal_date": series.dates[signal_index], "reason": "NO_BAR_NEXT_SESSION"}
    if fill_index >= len(series):
        return None
    entry, stop, t1, t2 = plan["entry"], plan["stop"], plan["t1"], plan["t2"]
    day_open, day_high = series.open[fill_index], series.high[fill_index]
    if day_high == series.low[fill_index] and day_open >= entry:
        # Locked at the upper circuit all day: buyers queue but rarely fill.
        return {"filled": False, "signal_date": series.dates[signal_index], "reason": "CIRCUIT_LOCKED"}
    if day_open >= entry:
        fill = day_open
    elif day_high >= entry:
        fill = entry
    else:
        return {"filled": False, "signal_date": series.dates[signal_index]}
    if fill >= t1:
        return {"filled": False, "signal_date": series.dates[signal_index], "reason": "GAP_AT_OR_ABOVE_T1"}
    initial_risk = fill - stop
    if initial_risk <= 0:
        return {"filled": False, "signal_date": series.dates[signal_index], "reason": "INVALID_FILL_RISK"}

    remaining, realised, legs = 1.0, 0.0, []
    current_stop, t1_hit = stop, False
    exit_reason, exit_index, exit_date = None, None, None

    def close_leg(fraction, price, reason, index, day=None):
        nonlocal remaining, realised
        realised += fraction * (price - fill)
        remaining -= fraction
        legs.append({"date": day or series.dates[index], "fraction": fraction, "price": round(price, 4), "reason": reason})

    for k in range(fill_index, len(series)):
        o, h, l, c = series.open[k], series.high[k], series.low[k], series.close[k]
        held = k - fill_index + 1
        if k > fill_index and h == l and (l <= current_stop or l < series.close[k - 1]):
            continue  # locked at the lower circuit: no sellers fill today; exit at the next open
        if k > fill_index and o <= current_stop:
            close_leg(remaining, o, "GAP_STOP", k)
        elif held > plan["time_stop_sessions"]:
            close_leg(remaining, o, "TIME_STOP", k)  # the time stop fell on a locked day
        elif l <= current_stop:
            close_leg(remaining, current_stop, "STOP" if not t1_hit else "TRAIL_STOP", k)
        else:
            # A gap above a target fills at the open (or at our fill on entry day), never below it.
            reference = o if k > fill_index else fill
            if not t1_hit and h >= t1:
                close_leg(0.5, max(t1, reference), "T1", k)
                t1_hit, current_stop = True, max(current_stop, fill)
            if remaining > 0 and h >= t2:
                close_leg(remaining, max(t2, reference), "T2", k)
            elif remaining > 0 and held >= plan["time_stop_sessions"]:
                close_leg(remaining, c, "TIME_STOP", k)
            elif remaining > 0 and t1_hit:
                current_stop = max(current_stop, min(series.low[k - 1], l))
        if remaining <= 1e-9:
            exit_reason, exit_index = legs[-1]["reason"], k
            break
    if exit_reason is None and sessions is not None:
        last = bisect_right(sessions, series.dates[-1])
        if len(sessions) - last >= STOPPED_AFTER_SESSIONS:
            # Nobody could sell after the last bar, so do not assume a price above the stop.
            # The exit is dated when the gap became known, so nothing learns of it early.
            exit_reason, exit_index = "STOPPED_TRADING", len(series) - 1
            exit_date = sessions[last + STOPPED_AFTER_SESSIONS - 1]
            close_leg(remaining, min(series.close[-1], stop), exit_reason, exit_index, exit_date)
    if exit_reason is None:
        close_leg(remaining, series.close[-1], "END_OF_DATA", len(series) - 1)
        exit_reason, exit_index = "END_OF_DATA", len(series) - 1
    if plan.get("round_trip_cost_per_share") and plan.get("entry"):
        cost = fill * plan["round_trip_cost_per_share"] / plan["entry"]
    else:
        cost = fill * cost_bps / 10_000
    net = realised - cost
    return {
        "filled": True,
        "signal_date": series.dates[signal_index],
        "entry_date": series.dates[fill_index],
        "exit_date": exit_date or series.dates[exit_index],
        "fill": round(fill, 4),
        "initial_stop": stop,
        "round_trip_cost_per_share": cost,
        "exit_reason": exit_reason,
        "legs": legs,
        "return_pct": net / fill,
        "r_multiple": net / initial_risk,
        "sessions_held": exit_index - fill_index + 1,
    }


def _stats(trades: list[dict]) -> dict:
    trades = [t for t in trades if t.get("exit_reason") != "END_OF_DATA"]
    if not trades:
        return {"trades": 0, "hit_rate": None, "expectancy_r": None, "avg_return_pct": None,
                "profit_factor": None, "avg_sessions_held": None, "worst_r": None, "max_losing_streak": 0,
                "gap_stop_rate": None, "avg_loss_beyond_stop_r": None}
    rs = [t["r_multiple"] for t in trades]
    gains, losses = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    streak = worst_streak = 0
    for r in rs:
        streak = streak + 1 if r <= 0 else 0
        worst_streak = max(worst_streak, streak)
    return {
        "trades": len(trades),
        "hit_rate": round(sum(r > 0 for r in rs) / len(rs), 4),
        "expectancy_r": round(sum(rs) / len(rs), 4),
        "avg_return_pct": round(sum(t["return_pct"] for t in trades) / len(trades), 5),
        "profit_factor": round(gains / losses, 3) if losses else None,
        "avg_sessions_held": round(sum(t["sessions_held"] for t in trades) / len(trades), 2),
        "worst_r": round(min(rs), 3),
        "max_losing_streak": worst_streak,
        "gap_stop_rate": round(sum(t["exit_reason"] == "GAP_STOP" for t in trades) / len(trades), 4),
        "avg_loss_beyond_stop_r": round(
            sum(-1 - r for r in rs if r < -1.05) / max(1, sum(1 for r in rs if r < -1.05)), 4),
    }


EXIT_GRACE_DAYS = 30


def run_backtest(connection, start: str, end: str, *, setups=None, setup_params=None, risk_params=None,
                 events=None, capital: float = DEFAULT_RISK_PARAMS["capital"], max_positions: int = 5,
                 progress=None, jev_client=None, jev_cache=None, jev_max_calls: int | None = 2000,
                 fast: bool = True) -> dict:
    """Walk forward over [start, end]. Returns per-setup stats, trades and a portfolio equity curve.

    Setup statistics come from every signal simulated independently (the
    signal study), so capacity limits do not hide how a setup behaves. The
    portfolio simulation then takes the highest-ranked signals up to
    ``max_positions`` to show a realistic equity curve.

    With ``jev_client``, every filled trade is also judged by Jev from an
    anonymized signal-day state, and the result carries a calibration report
    that decides whether Jev may influence future scans.

    ``fast`` replays sessions from one load of the data. It falls back to
    rebuilding every session when any row arrived after its session's cutoff.
    """
    budget = JudgeBudget(jev_max_calls)
    setup_names = list(SETUPS)
    model = WalkForwardModel(setup_names)
    risk = {**DEFAULT_RISK_PARAMS, **(risk_params or {}), "capital": capital}
    cost_bps = risk["round_trip_cost_bps"]
    # Signals only use bars up to each day (features are causal), but open
    # trades near ``end`` need later bars to reach their exits.
    later = trading_dates(connection, _shift(end, 1), _shift(end, EXIT_GRACE_DAYS))
    data_through = later[-1] if later else end
    days = trading_dates(connection, start, end)
    replay = build_replay(connection, start, days, data_through, events=events) if fast else None
    # Fills and exits need prices only, not features.
    histories = {symbol: Features(symbol, series, {}) for symbol, series in
               load_histories(connection, data_through, start=_shift(start, -420)).items()}
    signal_trades, daily_candidates = [], {}
    sessions = trading_dates(connection, _shift(start, -420), data_through, known_at=cutoff(data_through))
    for n, day in enumerate(days):
        model.maybe_refit(day, [t for t in signal_trades if t["exit_reason"] != "END_OF_DATA"])
        restrictions = restrictions_on(connection, day, through=_shift(day, 4))
        signal_universe = replay.universe(day) if replay else \
            prepare_universe(connection, day, start=start, events=events)
        result = evaluate_day(signal_universe, day, setups=setups, setup_params=setup_params,
                              risk_params=risk, restrictions=restrictions)
        daily_candidates[day] = (result["regime"]["label"], result["candidates"])
        for candidate in result["candidates"]:
            f = histories[candidate["symbol"]]
            factor = adjustment_factor(f.series, day)
            plan = dict(candidate["plan"])
            for key in ("entry", "stop", "t1", "t2", "round_trip_cost_per_share"):
                if plan.get(key) is not None:
                    plan[key] *= factor
            trade = simulate_trade(f.series, f.index_of(day), plan, cost_bps=cost_bps, sessions=sessions)
            if trade and trade["filled"]:
                trade["price_scale"] = 1 / factor
                for key in ("fill", "initial_stop", "round_trip_cost_per_share"):
                    trade[key] /= factor
                for leg in trade["legs"]:
                    leg["price"] /= factor
            if trade and trade["filled"]:
                trade.update(symbol=candidate["symbol"], setup=candidate["setup"],
                             regime=result["regime"]["label"], score=candidate["score"]["total"],
                             shares=_fill_shares(candidate["plan"], trade, capital),
                             t1_hit=any(leg["reason"] in {"T1", "T2"} for leg in trade["legs"]))
                if not trade["shares"]:
                    continue  # A gap can make even one share exceed the frozen budgets.
                signal_f = signal_universe.features[candidate["symbol"]]
                state = candidate_state(candidate, signal_f.at(signal_f.index_of(day)), result["regime"])
                trade["model_features"] = feature_vector(state, setup_names)
                trade["model_p"] = model.predict(trade["model_features"])
                if jev_client is not None:
                    judgment = judge_state(state, jev_client, jev_cache, budget)
                    trade["jev"] = judgment
                    trade["jev_p"] = judgment.get("follow_through")
                signal_trades.append(trade)
        if progress:
            progress(n + 1, len(days))

    by_setup: dict = defaultdict(list)
    by_setup_regime: dict = defaultdict(lambda: defaultdict(list))
    for trade in signal_trades:
        by_setup[trade["setup"]].append(trade)
        by_setup_regime[trade["setup"]][trade["regime"]].append(trade)
    setups_report = {
        name: {"overall": _stats(trades),
               "by_regime": {regime: _stats(items) for regime, items in sorted(by_setup_regime[name].items())}}
        for name, trades in sorted(by_setup.items())
    }
    portfolio = _portfolio(histories, days, daily_candidates, signal_trades, capital, max_positions,
                           index_closes(connection, BENCHMARK_INDEX, end), risk["max_per_sector"])
    for trade in signal_trades:
        trade["exit_after_period"] = trade["exit_date"] > end
    t1_base_rates = {
        name: round(sum(t["t1_hit"] for t in trades if t["exit_reason"] != "END_OF_DATA") /
                    sum(t["exit_reason"] != "END_OF_DATA" for t in trades), 4)
        for name, trades in sorted(by_setup.items())
        if any(t["exit_reason"] != "END_OF_DATA" for t in trades)
    }
    completed_trades = [t for t in signal_trades if t["exit_reason"] != "END_OF_DATA"]
    model_report = {
        **evaluate_jev(completed_trades, key="model_p"),
        "feature_version": MODEL_FEATURE_VERSION,
        "walk_forward_fits": model.fits,
        "coefficients": None,
    }
    if len(completed_trades) >= model.min_train and len({t["t1_hit"] for t in completed_trades}) == 2:
        final = LogisticModel.fit([t["model_features"] for t in completed_trades],
                                  [int(t["t1_hit"]) for t in completed_trades])
        model_report["coefficients"] = final.to_dict()
    for trade in signal_trades:
        trade.pop("model_features", None)
    jev = None
    if jev_client is not None:
        jev = {
            **evaluate_jev(completed_trades),
            "question_bank_version": CANDIDATE_QUESTION_BANK_VERSION,
            "model_requested": getattr(jev_client, "model", "unknown"),
            "models_returned": sorted({t["jev"]["model"] for t in signal_trades
                                       if t.get("jev", {}).get("status") == "JUDGED"}),
            "usage": budget.report(),
        }
    return {
        "period": {"from": start, "to": end, "trading_days": len(days), "data_through": data_through},
        "capital": capital,
        "max_positions": max_positions,
        "risk_params": {k: v for k, v in risk.items() if not isinstance(v, tuple)},
        "setup_params": setup_params or {},
        "overall": _stats(signal_trades),
        "censored_trades": sum(t["exit_reason"] == "END_OF_DATA" for t in signal_trades),
        "stopped_trading_trades": sum(t["exit_reason"] == "STOPPED_TRADING" for t in signal_trades),
        "setups": setups_report,
        "t1_base_rates": t1_base_rates,
        "jev": jev,
        "model": model_report,
        "portfolio": portfolio,
        "trades": signal_trades,
        "notes": [
            "Daily bars cannot show intraday order: a bar touching stop and target counts as a stop.",
            "A stock that stops trading closes at its last close or the stop, whichever is lower. A renamed "
            "symbol looks the same, so check these trades.",
            "Costs are the round-trip estimate plus depository charges and square-root impact; "
            "income tax and impact in stressed markets are not modelled.",
            "Results are in-sample for any parameter tuned on this period.",
        ],
    }


def _trade_cost(trade: dict) -> float:
    """Use the fill-time estimate; legacy reports can reconstruct it from returns."""
    if "round_trip_cost_per_share" in trade:
        return trade["round_trip_cost_per_share"]
    return max(0.0, sum(leg["fraction"] * leg["price"] for leg in trade["legs"])
               - trade["fill"] * (1 + trade["return_pct"]))


def _fill_shares(plan: dict, trade: dict, cash: float) -> int:
    """Shrink a gap fill to its frozen risk, exposure and available-cash budgets."""
    planned = plan.get("shares") or 0
    if not planned:
        return 0
    fill, cost = trade["fill"], _trade_cost(trade)
    entry = plan.get("entry", fill)
    exposure = plan.get("position_value")
    if exposure is None:
        exposure = planned * entry
    limits = [planned, math.floor(max(0, cash) / fill), math.floor(max(0, exposure) / fill)]
    stop = plan.get("stop", trade.get("initial_stop"))
    if stop is not None:
        actual_risk = fill - stop + cost
        frozen_risk = plan.get("planned_loss")
        if frozen_risk is None:
            frozen_risk = planned * (entry - stop + plan.get("round_trip_cost_per_share", cost))
        if actual_risk <= 0 or frozen_risk <= 0:
            return 0
        limits.append(math.floor(frozen_risk / actual_risk))
    return max(0, min(limits))


SESSIONS_PER_YEAR = 250


def _risk_adjusted(equity: list[float], max_drawdown: float) -> dict:
    """Annualised return and volatility measures; ``None`` when the sample cannot support one."""
    empty = dict.fromkeys(("cagr", "annual_volatility", "sharpe", "sortino", "calmar"))
    returns = [b / a - 1 for a, b in zip(equity, equity[1:]) if a > 0]
    if len(returns) < 20 or equity[-1] <= 0:
        return {**empty, "note": "Needs at least 20 sessions"}
    mean = sum(returns) / len(returns)
    deviation = math.sqrt(sum((r - mean) ** 2 for r in returns) / (len(returns) - 1))
    downside = math.sqrt(sum(min(r, 0.0) ** 2 for r in returns) / len(returns))
    scale = math.sqrt(SESSIONS_PER_YEAR)
    cagr = (equity[-1] / equity[0]) ** (SESSIONS_PER_YEAR / len(returns)) - 1
    return {
        "cagr": round(cagr, 5),
        "annual_volatility": round(deviation * scale, 5),
        "sharpe": round(mean / deviation * scale, 3) if deviation > 1e-12 else None,
        "sortino": round(mean / downside * scale, 3) if downside > 1e-12 else None,
        "calmar": round(cagr / -max_drawdown, 3) if max_drawdown < 0 else None,
        "note": f"Annualised over {SESSIONS_PER_YEAR} sessions with a zero risk-free rate; idle cash earns nothing.",
    }


def _portfolio(histories, days, daily_candidates, signal_trades, capital, max_positions, benchmark,
               max_per_sector: int = 0) -> dict:
    # Submit ranked orders at the signal close; execute only on their entry session.
    trades_by_key = {(t["symbol"], t["signal_date"]): t for t in signal_trades}
    pending = defaultdict(list)
    for day, (_, candidates) in daily_candidates.items():
        for candidate in candidates:
            trade = trades_by_key.get((candidate["symbol"], day))
            if trade is not None:
                pending[trade["entry_date"]].append((candidate, trade))
    open_positions = []
    taken, cash, equity_curve, exposure = [], capital, [], []

    def settle(position, day):
        nonlocal cash
        trade = position["trade"]
        for index, leg in enumerate(trade["legs"]):
            if index in position["settled"] or leg["date"] > day or leg["reason"] == "END_OF_DATA":
                continue
            fraction = leg["fraction"]
            cost = _trade_cost(trade)
            cash += position["shares"] * fraction * (leg["price"] - cost)
            position["remaining"] -= fraction
            position["settled"].add(index)

    for day in days:
        # Opening entries use prior-close cash. Intraday exit proceeds cannot
        # fund an opening order whose execution time is unknown from daily bars.
        busy = {p["trade"]["symbol"] for p in open_positions}
        for candidate, trade in pending.get(day, []):
            if len(open_positions) >= max_positions:
                break
            shares, sector = _fill_shares(candidate["plan"], trade, cash), candidate.get("sector")
            if not shares or trade["symbol"] in busy:
                continue
            if max_per_sector and sector is not None and sum(
                    p["sector"] == sector for p in open_positions) >= max_per_sector:
                continue
            cost = shares * trade["fill"]
            if cost > cash:
                continue
            cash -= cost
            open_positions.append({"trade": trade, "shares": shares, "remaining": 1.0,
                                   "settled": set(), "sector": sector})
            taken.append(dict(trade, shares=shares, sector=sector))
            busy.add(trade["symbol"])
        for position in open_positions:
            settle(position, day)
        open_positions = [p for p in open_positions if p["remaining"] > 1e-9]
        marked = cash
        for position in open_positions:
            trade = position["trade"]
            series = histories[trade["symbol"]].series
            index = bisect_right(series.dates, day) - 1
            price = series.close[index] * trade.get("price_scale", 1.0) if index >= 0 else trade["fill"]
            marked += position["shares"] * position["remaining"] * price
        exposure.append(1 - cash / marked if marked > 0 else 0.0)
        equity_curve.append({"date": day, "equity": round(marked, 2)})
    final = equity_curve[-1]["equity"] if equity_curve else capital
    peak, max_drawdown = capital, 0.0
    for point in equity_curve:
        peak = max(peak, point["equity"])
        max_drawdown = min(max_drawdown, point["equity"] / peak - 1)
    bench_days = [day for day in days if day in benchmark]
    bench_return = (benchmark[bench_days[-1]] / benchmark[bench_days[0]] - 1) if len(bench_days) >= 2 else None
    return {
        "trades_taken": len(taken),
        "final_equity": round(final, 2),
        "total_return": round(final / capital - 1, 5),
        "max_drawdown": round(max_drawdown, 5),
        "risk_adjusted": _risk_adjusted([capital] + [p["equity"] for p in equity_curve], max_drawdown),
        "average_exposure": round(sum(exposure) / len(exposure), 4) if exposure else None,
        "benchmark": BENCHMARK_INDEX,
        "benchmark_return": None if bench_return is None else round(bench_return, 5),
        "stats": _stats([t for t in taken if days and t["exit_date"] <= days[-1]]),
        "open_positions": len(open_positions),
        "equity_curve": equity_curve,
    }

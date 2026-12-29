"""Pre-trade portfolio limits. Orders are shrunk to fit; an order that cannot fit is refused."""

import math

DEFAULT_LIMITS = {
    "max_open_risk_pct": 0.06,        # loss if every stop fills at its price, as a share of equity
    "max_position_pct": 0.20,
    "max_sector_pct": 0.35,
    "max_positions": 10,
    "max_correlation": 0.80,          # with any current holding, 60 sessions
    "max_account_drawdown": 0.10,     # stop opening trades beyond this fall from peak equity
}


def validate_limits(limits: dict | None) -> dict:
    merged = {**DEFAULT_LIMITS, **(limits or {})}
    unknown = sorted(set(merged) - set(DEFAULT_LIMITS))
    if unknown:
        raise ValueError(f"Unknown portfolio limits: {', '.join(unknown)}")
    for name, value in merged.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{name} must be a finite number")
        if name == "max_positions":
            if value != int(value) or value < 1:
                raise ValueError("max_positions must be a positive whole number")
        elif not 0 < value <= 1:
            raise ValueError(f"{name} must be in (0, 1]")
    return merged


class PortfolioBudget:
    """What is left to spend. ``approve`` reserves room, so ranked orders share one budget."""

    def __init__(self, *, equity: float, cash: float, open_risk: float = 0.0, positions=(), sector_values=None,
                 limits: dict | None = None):
        for name, value in (("equity", equity), ("cash", cash), ("open_risk", open_risk)):
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative")
        if equity <= 0:
            raise ValueError("equity must be positive")
        self.limits = validate_limits(limits)
        self.equity, self.cash, self.open_risk = equity, cash, open_risk
        self.symbols = set(positions)
        self.sector_values = dict(sector_values or {})

    def approve(self, symbol: str, sector: str | None, plan: dict, *, cost_at=None, veto=None) -> dict:
        """Shares allowed for a planned order, with the limit that bound it.

        ``cost_at(shares)`` re-prices a shrunk order, because fixed charges weigh more on
        fewer shares. ``veto(shares, cost)`` may return a reason to refuse the final size.
        """
        # Stocks without a known sector share one bucket, so missing data cannot lift the limit.
        sector = sector or "UNKNOWN"
        def refuse(reason):
            return {"approved": False, "shares": 0, "reason": reason, "binding": None}

        planned = plan.get("shares") or 0
        entry, stop, cost = plan["entry"], plan["stop"], plan["round_trip_cost_per_share"]
        cost_at = cost_at or (lambda shares: cost)
        if planned < 1 or entry <= stop:
            return refuse("The plan has no executable size")
        if symbol in self.symbols:
            return refuse("Already held; averaging into a position is not allowed")
        if len(self.symbols) >= self.limits["max_positions"]:
            return refuse(f"Already at {self.limits['max_positions']:g} positions")
        risk_room = self.limits["max_open_risk_pct"] * self.equity - self.open_risk
        used = self.sector_values.get(sector, 0.0)
        shares, binding = planned, "planned size"
        while True:  # Each pass can only lower ``shares``, so this ends.
            cost = cost_at(shares)
            loss = entry - stop + cost
            room = {
                "planned size": shares,
                "cash": math.floor(self.cash / (entry + cost)),
                "open-risk limit": math.floor(risk_room / loss),
                "position limit": math.floor(self.limits["max_position_pct"] * self.equity / entry),
                f"{sector} sector limit" if sector == "UNKNOWN" else "sector limit":
                    math.floor((self.limits["max_sector_pct"] * self.equity - used) / entry),
            }
            tightest = min(room, key=room.get)
            if room[tightest] >= shares:
                break
            shares, binding = room[tightest], tightest
            if shares < 1:
                return refuse(f"No room left under the {binding}")
            if shares * 4 < planned:
                return refuse(f"Less than a quarter of the plan fits under the {binding}")
        reason = veto(shares, cost) if veto else None
        if reason:
            return refuse(reason + ("" if binding == "planned size" else f" (size bound by {binding})"))
        self.symbols.add(symbol)
        self.cash -= shares * (entry + cost)
        self.open_risk += shares * loss
        self.sector_values[sector] = used + shares * entry
        return {"approved": True, "shares": shares, "cost_per_share": round(cost, 4), "position_value": round(shares * entry, 2),
                "planned_loss": round(shares * loss, 2), "binding": binding,
                "reason": f"{shares} of {planned} planned shares"}

    def snapshot(self) -> dict:
        return {"equity": round(self.equity, 2), "cash": round(self.cash, 2),
                "open_risk": round(self.open_risk, 2), "open_risk_pct": round(self.open_risk / self.equity, 4),
                "positions": len(self.symbols)}

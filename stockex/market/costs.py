"""Itemised charges for NSE and BSE cash-equity trades.

Rates are dated and sourced so a stale schedule is visible. Brokerage and the
depository (DP) charge differ by broker: the defaults are Zerodha's published
prices, so replace them with your own contract note's rates.

Statutory rates were read from https://zerodha.com/charges/ in December 2026.
NSE's own fee table could not be fetched, so check it before relying on the
last decimal place.
"""

from dataclasses import asdict, dataclass, replace
import math


@dataclass(frozen=True)
class ChargeSchedule:
    """Rates are fractions of traded value; rupee amounts are per order or per sell day."""

    name: str
    stt_buy: float
    stt_sell: float
    stamp_buy: float
    transaction_nse: float = 0.0000307
    transaction_bse: float = 0.0000375
    sebi: float = 0.000001
    gst: float = 0.18
    dp_per_sell_day: float = 0.0
    brokerage_rate: float = 0.0
    brokerage_cap: float = 0.0
    effective_from: str = "2026-03-01"
    source: str = "https://zerodha.com/charges/ (read December 2026)"


DELIVERY = ChargeSchedule("DELIVERY", stt_buy=0.001, stt_sell=0.001, stamp_buy=0.00015, dp_per_sell_day=15.34)
INTRADAY = ChargeSchedule("INTRADAY", stt_buy=0.0, stt_sell=0.00025, stamp_buy=0.00003,
                          brokerage_rate=0.0003, brokerage_cap=20.0)
SCHEDULES = {"delivery": DELIVERY, "intraday": INTRADAY}


def _positive(name: str, value, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or value < 0 or (value == 0 and not allow_zero):
        raise ValueError(f"{name} must be a {'non-negative' if allow_zero else 'positive'} finite number")
    return float(value)


def itemise(buy_value: float, sell_value: float, *, schedule: ChargeSchedule = DELIVERY, exchange: str = "NSE",
            sell_days: int = 1) -> dict:
    """Charges in rupees for one round trip. ``sell_days`` counts days with a delivery sale."""
    buy_value, sell_value = _positive("buy_value", buy_value), _positive("sell_value", sell_value, allow_zero=True)
    if exchange not in {"NSE", "BSE"}:
        raise ValueError("exchange must be NSE or BSE")
    if isinstance(sell_days, bool) or not isinstance(sell_days, int) or sell_days < 0:
        raise ValueError("sell_days must be a non-negative integer")
    rate = schedule.transaction_nse if exchange == "NSE" else schedule.transaction_bse
    brokerage = sum(min(value * schedule.brokerage_rate, schedule.brokerage_cap) for value in (buy_value, sell_value))
    turnover = buy_value + sell_value
    transaction, sebi = turnover * rate, turnover * schedule.sebi
    items = {
        "brokerage": brokerage,
        "stt": buy_value * schedule.stt_buy + sell_value * schedule.stt_sell,
        "exchange_transaction": transaction,
        "sebi": sebi,
        "stamp_duty": buy_value * schedule.stamp_buy,
        "gst": (brokerage + transaction + sebi) * schedule.gst,
        "dp_charge": schedule.dp_per_sell_day * sell_days,
    }
    total = sum(items.values())
    return {
        "schedule": schedule.name, "exchange": exchange, "effective_from": schedule.effective_from,
        "source": schedule.source, "buy_value": buy_value, "sell_value": sell_value, "sell_days": sell_days,
        "items": {key: round(value, 4) for key, value in items.items()},
        "total": round(total, 4),
        "bps_of_buy_value": round(total / buy_value * 10_000, 3),
        "gross_pnl": round(sell_value - buy_value, 4),
        "net_pnl": round(sell_value - buy_value - total, 4),
    }


def proportional_bps(schedule: ChargeSchedule = DELIVERY, exchange: str = "NSE") -> float:
    """Round-trip charges that scale with value, in basis points, excluding brokerage and DP."""
    return itemise(1e6, 1e6, schedule=replace(schedule, brokerage_rate=0.0, dp_per_sell_day=0.0),
                   exchange=exchange, sell_days=0)["bps_of_buy_value"]


def cost_report(price: float, shares: int, *, exit_price: float | None = None, product: str = "delivery",
                exchange: str = "NSE", sell_days: int = 1, dp_per_sell_day: float | None = None,
                spread_bps: float = 0.0) -> dict:
    """Itemised cost of one trade and the exit price needed to break even."""
    price = _positive("price", price)
    if isinstance(shares, bool) or not isinstance(shares, int) or shares < 1:
        raise ValueError("shares must be a positive integer")
    if product not in SCHEDULES:
        raise ValueError(f"product must be one of: {', '.join(SCHEDULES)}")
    schedule = SCHEDULES[product]
    if dp_per_sell_day is not None:
        schedule = replace(schedule, dp_per_sell_day=_positive("dp_per_sell_day", dp_per_sell_day, allow_zero=True))
    spread_bps = _positive("spread_bps", spread_bps, allow_zero=True)
    exit_price = price if exit_price is None else _positive("exit_price", exit_price)

    def net(exit_at: float) -> float:
        report = itemise(price * shares, exit_at * shares, schedule=schedule, exchange=exchange, sell_days=sell_days)
        return report["net_pnl"] - price * shares * spread_bps / 10_000

    low, high = price, price * 2
    while net(high) < 0:
        high *= 2
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if net(middle) < 0 else (low, middle)
    report = itemise(price * shares, exit_price * shares, schedule=schedule, exchange=exchange, sell_days=sell_days)
    spread = price * shares * spread_bps / 10_000
    return {
        **report, "price": price, "shares": shares, "exit_price": exit_price, "assumed_spread_cost": round(spread, 4),
        "net_pnl": round(report["net_pnl"] - spread, 4), "break_even_exit": round(high, 4),
        "rates": asdict(schedule),
        "excludes": ["income tax on gains", "bid-ask spread unless supplied", "market impact", "late or penalty charges"],
    }

"""Write small CSV files in NSE end-of-day layouts for tests."""

from datetime import date

from stockex.demo import cm_full_line, generate_market, index_line, nse_date, udiff_line, weekdays  # noqa: F401
from stockex.demo import write_ban, write_cm_full, write_index, write_index_members, write_udiff  # noqa: F401


DEALS_HEADER = "Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks"


def deal_line(day, symbol, client, side, quantity, price):
    return f'{nse_date(day).upper()},{symbol},{symbol} LTD,{client},{side},"{quantity:,}",{price:.2f},-'


def write_deals(path, lines):
    path.write_text(DEALS_HEADER + "\n" + "\n".join(lines) + "\n", encoding="utf-8")


def make_series(bars, symbol="TEST", start=date(2025, 1, 1)):
    """Build a PriceSeries from (open, high, low, close, volume, delivery_pct) tuples."""
    from stockex.market.queries import PriceSeries

    series = PriceSeries(symbol)
    previous = None
    for day, (o, h, l, c, v, d) in zip(weekdays(start, len(bars)), bars):
        series.append({
            "trade_date": day.isoformat(), "open": o, "high": h, "low": l, "close": c,
            "prev_close": previous, "volume": v, "traded_value": c * v,
            "delivery_qty": None if d is None else int(v * d / 100), "delivery_pct": d, "series": "EQ",
        })
        previous = c
    return series


def trend_bars(start_price, count, daily_return=0.0, *, range_pct=0.02, volume=1_000_000, delivery=40.0,
               wiggle=0.0):
    """Smooth trend bars; ``wiggle`` adds a deterministic zig-zag."""
    bars, price = [], start_price
    for index in range(count):
        close = price * (1 + daily_return) * (1 + (wiggle if index % 2 else -wiggle))
        high, low = max(price, close) * (1 + range_pct / 2), min(price, close) * (1 - range_pct / 2)
        bars.append((price, high, low, close, volume, delivery))
        price = close
    return bars


def benchmark_for(series, daily_return=0.0, start=20000.0):
    closes, value = {}, start
    for day in series.dates:
        closes[day] = value
        value *= 1 + daily_return
    return closes


CORP_ACTIONS_HEADER = ('"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE",'
                       '"BOOK CLOSURE START DATE","BOOK CLOSURE END DATE"')


def write_corp_actions(path, rows):
    """rows: (symbol, purpose, ex_date)"""
    lines = [f'"{s}","{s} LTD","EQ","{purpose}","10","{nse_date(ex)}","-","-","-"' for s, purpose, ex in rows]
    path.write_text(CORP_ACTIONS_HEADER + "\n" + "\n".join(lines) + "\n", encoding="utf-8")


def write_announcements(path, rows):
    """rows: (symbol, subject, day, 'HH:MM:SS')"""
    header = '"SYMBOL","COMPANY NAME","SUBJECT","DETAILS","BROADCAST DATE/TIME","RECEIPT","DISSEMINATION"'
    lines = [f'"{s}","{s} LTD","{subject}","{subject} details","{nse_date(day)} {clock}","-","-"'
             for s, subject, day, clock in rows]
    path.write_text(header + "\n" + "\n".join(lines) + "\n", encoding="utf-8")

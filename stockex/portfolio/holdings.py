"""Read a holdings CSV: a broker export or the three columns symbol, quantity, average_price."""

import csv
from dataclasses import dataclass
from datetime import date
import math
import os
from pathlib import Path
import re

MAX_BYTES = 5_000_000
MAX_ROWS = 5_000
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&\-]{0,29}")
# Column names seen in common broker exports, compared without case, spaces or punctuation.
_ALIASES = {
    "symbol": ("symbol", "instrument", "tradingsymbol", "scrip", "stocksymbol"),
    "quantity": ("quantity", "qty", "quantityavailable", "netqty", "totalquantity"),
    "average_price": ("averageprice", "avgcost", "avgprice", "averagecost", "buyaverage", "averagebuyprice"),
    "stop": ("stop", "stoploss", "stopprice"),
    "entry_date": ("entrydate",),
}


@dataclass(frozen=True)
class Holding:
    symbol: str
    quantity: int
    average_price: float
    stop: float | None = None
    entry_date: str | None = None


def _key(name) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _number(text: str, name: str, line: int) -> float:
    try:
        value = float(text.replace(",", "").replace("₹", "").strip())
    except ValueError as error:
        raise ValueError(f"Holdings line {line}: {name} is not a number") from error
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"Holdings line {line}: {name} must be positive and finite")
    return value


def load_holdings(path) -> list[Holding]:
    """Parse long cash-equity holdings; any malformed row rejects the whole file."""
    path = Path(path)
    if os.path.getsize(path) > MAX_BYTES:
        raise ValueError(f"Holdings file is larger than {MAX_BYTES} bytes")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    # Broker exports often put a title block above the header row.
    header_index = next((n for n, row in enumerate(rows) if {_key(cell) for cell in row} & set(_ALIASES["symbol"])
                         and {_key(cell) for cell in row} & set(_ALIASES["quantity"])), None)
    if header_index is None:
        raise ValueError("Holdings need symbol, quantity and average_price columns")
    header = [_key(cell) for cell in rows[header_index]]
    columns = {}
    for field, aliases in _ALIASES.items():
        found = [n for n, name in enumerate(header) if name in aliases]
        if len(found) > 1:
            raise ValueError(f"Holdings have more than one {field} column")
        if found:
            columns[field] = found[0]
    if "average_price" not in columns:
        raise ValueError("Holdings need an average_price column")
    if len(rows) - header_index - 1 > MAX_ROWS:
        raise ValueError(f"Holdings have more than {MAX_ROWS} rows")
    holdings, seen = [], set()
    for line, row in enumerate(rows[header_index + 1:], header_index + 2):
        cells = {field: row[n].strip() if n < len(row) else "" for field, n in columns.items()}
        if not any(cell.strip() for cell in row) or cells["symbol"].lower() in {"total", "grand total"}:
            continue
        symbol = re.sub(r"-(EQ|BE)$", "", cells["symbol"].upper())
        if not _SYMBOL.fullmatch(symbol):
            raise ValueError(f"Holdings line {line}: invalid symbol")
        if symbol in seen:
            raise ValueError(f"Holdings line {line}: {symbol} appears twice; combine the rows")
        quantity = _number(cells["quantity"], "quantity", line)
        if quantity != int(quantity):
            raise ValueError(f"Holdings line {line}: quantity must be a whole number of shares")
        entry_date = cells.get("entry_date") or None
        if entry_date:
            try:
                entry_date = date.fromisoformat(entry_date).isoformat()
            except ValueError as error:
                raise ValueError(f"Holdings line {line}: entry_date must be YYYY-MM-DD") from error
        seen.add(symbol)
        holdings.append(Holding(symbol, int(quantity), _number(cells["average_price"], "average_price", line),
                                _number(cells["stop"], "stop", line) if cells.get("stop") else None, entry_date))
    return holdings

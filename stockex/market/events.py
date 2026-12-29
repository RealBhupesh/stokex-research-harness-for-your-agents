"""Read the user's event calendar: a CSV of symbol,date,type rows."""

import csv
from pathlib import Path

from .importers import parse_date


def load_events(path: Path | None) -> dict:
    if path is None:
        return {}
    events: dict = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for line_number, row in enumerate(csv.DictReader(handle), 2):
            try:
                symbol, day, kind = row["symbol"].strip().upper(), parse_date(row["date"]), row["type"].strip().upper()
            except (KeyError, AttributeError) as error:
                raise ValueError(f"{path}:{line_number}: events need symbol,date,type columns") from error
            except Exception as error:
                raise ValueError(f"{path}:{line_number}: {error}") from error
            # One line of bounded text; two events on one day are both kept.
            kind = " ".join(kind.split())[:80]
            if not symbol or not kind:
                raise ValueError(f"{path}:{line_number}: symbol and type must not be empty")
            known = events.setdefault(symbol, {}).get(day)
            events[symbol][day] = kind if known is None or known == kind else f"{known}; {kind}"
    return events

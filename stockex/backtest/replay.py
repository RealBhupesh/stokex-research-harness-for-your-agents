"""Fast walk-forward replay that reproduces ``prepare_universe`` for every session.

The direct method reloads and re-featurises the whole market once per session,
so its cost grows with sessions x history. This replay loads history once and
relies on two facts:

- every feature is causal, so a feature table built through a later session has
  the same values at earlier bars;
- a symbol's adjusted history changes only when an adjustment becomes visible
  (an ex-date passes, or a corporate action is published). Between those points,
  an *adjustment epoch*, one feature table serves every session.

Both need each row to have been available at its own session's cutoff. If any
row in the window arrived late, ``build_replay`` returns ``None`` and the caller
uses the direct method. ``tests/test_replay.py`` checks that both methods give
identical results.
"""

from bisect import bisect_right

from ..market.corporate import adjustment_events, apply_adjustments
from ..market.queries import (
    announcement_annotation_times, cutoff, deals_between, futures_history, index_closes, load_histories,
    sector_maps_by_day, trading_dates,
)
from ..signals.fo import fo_features
from ..signals.indicators import compute_features
from ..signals.regime import BENCHMARK_INDEX, VIX_INDEX, benchmark_trend, vix_state
from ..signals.scan import Universe, _announcement_catalysts, _shift

_LATE_TABLES = (("bars", ""), ("index_bars", ""), ("fo_bars", " AND instrument = 'FUT'"))
SECTOR_WINDOWS = (20, 60)


class _VisibleDeals:
    """Deals visible at one session's cutoff, filtered only for symbols that are asked for."""

    def __init__(self, by_symbol: dict, day: str):
        self._by_symbol, self._day, self._cutoff = by_symbol, day, cutoff(day)

    def get(self, symbol, default=None):
        rows = [deal for deal in self._by_symbol.get(symbol, ())
                if deal["deal_date"] <= self._day and deal["available_at"] <= self._cutoff]
        return rows or default


class _SymbolReplay:
    """One symbol's raw bars and the sessions at which its adjustment set changes."""

    def __init__(self, series, actions: list[dict], sessions: list[str], days: list[str], futures: dict | None):
        self.raw, self.sessions, self.futures = series, sessions, futures
        self.actions = []
        for action in actions:
            first = next((day for day in days if day >= action["ex_date"]
                          and cutoff(day) >= action["available_at"]), None)
            if first is not None:
                self.actions.append((first, action))
        inferred = [event["ex_date"] for event in adjustment_events(series, [], sessions)]
        self.boundaries = sorted({first for first, _ in self.actions} | set(inferred))
        self.epoch, self.features, self.fo = None, None, None

    def on(self, day: str, benchmark):
        if day < self.raw.dates[0]:
            return None
        epoch = bisect_right(self.boundaries, day)
        if epoch != self.epoch:
            end = self.boundaries[epoch] if epoch < len(self.boundaries) else None
            length = len(self.raw) if end is None else sum(date < end for date in self.raw.dates)
            series = self.raw.truncated(length)
            visible = [action for first, action in self.actions if first <= day]
            apply_adjustments(series, adjustment_events(series, visible, self.sessions))
            features = compute_features(series, benchmark)
            for window in SECTOR_WINDOWS:
                features.columns[f"sector_ret{window}"] = [None] * length
                features.columns[f"rs_sector{window}"] = [None] * length
            self.fo = fo_features(series.dates, self.futures, [event["ex_date"] for event in series.adjustments])
            self.epoch, self.features = epoch, features
        return self.features


class Replay:
    def __init__(self, connection, start: str, days: list[str], data_through: str, *, events=None,
                 lookback_days: int = 420):
        self.connection, self.events = connection, dict(events or {})
        self.load_from = _shift(start, -lookback_days)
        self.benchmark = index_closes(connection, BENCHMARK_INDEX, data_through)
        self.trend = benchmark_trend(self.benchmark) if self.benchmark else {}
        vix = index_closes(connection, VIX_INDEX, data_through)
        self.vix = vix_state(vix) if vix else {}
        sessions = trading_dates(connection, self.load_from, data_through)
        last = days[-1]
        actions: dict = {}
        for row in connection.execute(
            "SELECT symbol, ex_date, kind, factor, available_at FROM corporate_actions "
            "WHERE ex_date <= ? AND available_at <= ? ORDER BY ex_date", (last, cutoff(last)),
        ):
            actions.setdefault(row["symbol"], []).append(dict(row))
        histories = load_histories(connection, last, start=self.load_from, adjust=False)
        futures = futures_history(connection, last, start=self.load_from)
        self.symbols = {symbol: _SymbolReplay(series, actions.get(symbol, []), sessions, days,
                                               futures.get(symbol)) for symbol, series in histories.items()}
        self.deals: dict = {}
        for deal in deals_between(connection, self.load_from, last):
            self.deals.setdefault(deal["symbol"], []).append(deal)
        self.sectors_by_day = sector_maps_by_day(connection, days)
        self.annotation_times = announcement_annotation_times(connection)
        self._catalysts, self._catalyst_key, self._last = {}, None, last

    def universe(self, day: str) -> Universe:
        """The market as ``prepare_universe(connection, day)`` sees it, valid for evaluating ``day``."""
        features, fo = {}, {}
        for symbol, replay in self.symbols.items():
            f = replay.on(day, self.benchmark or None)
            if f is not None:
                features[symbol], fo[symbol] = f, replay.fo
        sectors = self.sectors_by_day.get(day, {})
        self._sector_strength(features, sectors, day)
        # Announcements after ``day`` map to later sessions, which evaluating ``day``
        # never reads. Model interpretations are different: one judged later would
        # relabel an earlier session, so rebuild whenever a new one becomes visible.
        key = bisect_right(self.annotation_times, cutoff(day))
        if key != self._catalyst_key:
            raw = {symbol: _RawDates(replay.raw) for symbol, replay in self.symbols.items()}
            self._catalysts = _announcement_catalysts(
                self.connection, raw, self.load_from, self._last, annotations_until=cutoff(day))
            self._catalyst_key = key
        return Universe(features=features, fo=fo, deals=_VisibleDeals(self.deals, day), events=self.events,
                        trend=self.trend, vix=self.vix, sectors=sectors, catalysts=self._catalysts,
                        sectors_by_day=self.sectors_by_day)

    @staticmethod
    def _sector_strength(features: dict, sectors: dict, day: str) -> None:
        """Fill the sector columns at ``day``, the only bar at which they are read."""
        rows = [(f, f.index_of(day), sectors.get(symbol)) for symbol, f in features.items()]
        rows = [row for row in rows if row[1] is not None]
        for window in SECTOR_WINDOWS:
            totals: dict = {}
            for f, i, sector in rows:
                value = f.columns[f"ret{window}"][i]
                if sector is not None and value is not None:
                    bucket = totals.setdefault(sector, [0.0, 0])
                    bucket[0] += value
                    bucket[1] += 1
            for f, i, sector in rows:
                bucket = totals.get(sector) if sector else None
                average = bucket[0] / bucket[1] if bucket and bucket[1] >= 3 else None
                value = f.columns[f"ret{window}"][i]
                f.columns[f"sector_ret{window}"][i] = average
                f.columns[f"rs_sector{window}"][i] = None if average is None or value is None else value - average


class _RawDates:
    """The minimum ``_announcement_catalysts`` needs from a feature table."""

    def __init__(self, series):
        self.series = series


def has_late_rows(connection, start: str, end: str) -> bool:
    """Whether any price row became available after its own session's cutoff."""
    suffix = cutoff("2000-01-01")[10:]
    return any(connection.execute(
        f"SELECT 1 FROM {table} WHERE trade_date BETWEEN ? AND ? AND available_at > trade_date || ?{extra} LIMIT 1",
        (start, end, suffix)).fetchone() for table, extra in _LATE_TABLES)


def build_replay(connection, start: str, days: list[str], data_through: str, *, events=None,
                 lookback_days: int = 420) -> Replay | None:
    # Index history has no start bound, so late index rows matter at any date.
    if not days or has_late_rows(connection, "0000-00-00", data_through):
        return None
    return Replay(connection, start, days, data_through, events=events, lookback_days=lookback_days)

"""``stockex demo``: the whole short-term workflow on generated data.

Demo prices are a martingale, so no setup has a real edge and an honest harness
should almost never enter a trade. The files use NSE's published column layouts.
"""

from contextlib import closing
from datetime import date, timedelta
import math
from pathlib import Path
import random
import shutil
import tempfile

from .backtest import build_scorecard, data_fingerprint, run_backtest
from .decision import decide, to_markdown
from .html_report import decision_html
from .market.importers import import_market_batch
from .market.queries import trading_dates
from .market.schema import open_market_db
from .operations import atomic_json
from .portfolio import load_holdings

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

CM_FULL_HEADER = (
    "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE,"
    " AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER"
)
UDIFF_HEADER = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,"
    "StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,"
    "SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,"
    "Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4"
)
INDEX_HEADER = (
    "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,"
    "Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield"
)

def nse_date(day: date) -> str:
    return f"{day.day:02d}-{MONTHS[day.month - 1]}-{day.year}"


def weekdays(start: date, count: int) -> list[date]:
    days, current = [], start
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days


def cm_full_line(symbol, day, o, h, l, c, prev, volume, deliv_pct=None, series="EQ"):
    turnover_lacs = c * volume / 100_000
    deliv_qty = "-" if deliv_pct is None else str(int(volume * deliv_pct / 100))
    deliv_per = "-" if deliv_pct is None else f"{deliv_pct:.2f}"
    return (
        f"{symbol}, {series}, {nse_date(day)}, {prev:.2f}, {o:.2f}, {h:.2f}, {l:.2f}, {c:.2f}, {c:.2f},"
        f" {c:.2f}, {volume}, {turnover_lacs:.2f}, {max(volume // 50, 1)}, {deliv_qty}, {deliv_per}"
    )


def write_cm_full(path, lines):
    path.write_text(CM_FULL_HEADER + "\n" + "\n".join(lines) + "\n", encoding="utf-8")


def udiff_line(day, segment, instrument_type, symbol, *, series="", expiry=None, strike="", option="",
               o=0.0, h=0.0, l=0.0, c=0.0, prev=0.0, underlying="", settle=None, oi="", oi_change="",
               volume=0, value=0.0, isin=""):
    expiry_text = expiry.isoformat() if expiry else ""
    settle = c if settle is None else settle
    return ",".join(str(cell) for cell in (
        day.isoformat(), day.isoformat(), segment, "NSE", instrument_type, "1", isin, symbol, series,
        expiry_text, expiry_text, strike, option, symbol, o, h, l, c, c, prev, underlying, settle,
        oi, oi_change, volume, value, 10, "F1", 1, "", "", "", "", "",
    ))


def write_udiff(path, lines):
    path.write_text(UDIFF_HEADER + "\n" + "\n".join(lines) + "\n", encoding="utf-8")


def index_line(name, day, o, h, l, c):
    return f"{name},{day.day:02d}-{day.month:02d}-{day.year},{o:.2f},{h:.2f},{l:.2f},{c:.2f},0,0,0,0,20,3,1.2"


def write_index(path, lines):
    path.write_text(INDEX_HEADER + "\n" + "\n".join(lines) + "\n", encoding="utf-8")


def write_ban(path, day, symbols):
    body = "\n".join(f"{index},{symbol}" for index, symbol in enumerate(symbols, 1))
    path.write_text(f"Securities in Ban For Trade Date {nse_date(day).upper()}:\n{body}\n", encoding="utf-8")


def write_index_members(path, rows):
    """rows: (symbol, industry)"""
    lines = [f"{s} Ltd.,{industry},{s},EQ,INE{index:09d}" for index, (s, industry) in enumerate(rows)]
    path.write_text("Company Name,Industry,Symbol,Series,ISIN Code\n" + "\n".join(lines) + "\n", encoding="utf-8")


def generate_market(root, *, symbols=30, days=300, fo_symbols=10, seed=7, start=date(2025, 6, 2), prefix="SYM",
                    fair=False):
    """Write a deterministic synthetic market as daily NSE files; return the file paths.

    Prices follow seeded random walks with per-symbol drift, occasional volume
    and delivery spikes, and futures open interest that moves with price, so
    every setup family has a chance to fire. That drift is a real edge for trend
    setups. ``fair=True`` removes it: tomorrow's expected price is always
    today's, so no rule can make money before costs.
    """
    rng = random.Random(seed)
    names = [f"{prefix}{index:02d}" for index in range(symbols)]
    drift = {name: rng.uniform(-0.0006, 0.0018) for name in names}
    vol = {name: rng.uniform(0.012, 0.028) for name in names}
    price = {name: rng.uniform(80, 1500) for name in names}
    base_volume = {name: rng.randint(400_000, 3_000_000) for name in names}
    oi = {name: rng.randint(2_000_000, 8_000_000) for name in names[:fo_symbols]}
    nifty, vix = 22000.0, 14.0
    files = []
    for day in weekdays(start, days):
        cm_lines, fo_lines, moves = [], [], []
        expiry = _last_thursday(day)
        next_expiry = _last_thursday(date(expiry.year + (expiry.month == 12), expiry.month % 12 + 1, 1))
        for name in names:
            if fair:
                spike = rng.random() < 0.03
                previous = price[name]
                open_, high, low, close = _fair_day(rng, previous, vol[name] * (2.5 if spike else 1))
            else:
                shock = rng.gauss(drift[name], vol[name])
                spike = rng.random() < 0.03
                if spike:
                    shock += rng.uniform(0.02, 0.07)
                previous = price[name]
                close = max(5.0, previous * math.exp(shock))
                gap = rng.gauss(0, vol[name] / 3) + (shock / 2 if spike else 0)
                open_ = max(5.0, previous * math.exp(gap))
                high = max(open_, close) * (1 + abs(rng.gauss(0, vol[name] / 2)))
                low = min(open_, close) * (1 - abs(rng.gauss(0, vol[name] / 2)))
            volume = int(base_volume[name] * math.exp(rng.gauss(0, 0.3)) * (rng.uniform(2.5, 5) if spike else 1))
            delivery = min(95.0, max(5.0, rng.gauss(40, 8) + (15 if spike else 0)))
            cm_lines.append(cm_full_line(name, day, open_, high, low, close, previous, volume, deliv_pct=delivery))
            price[name] = close
            moves.append(close / previous - 1)
            if name in oi:
                oi[name] = max(100_000, int(oi[name] * (1 + 1.5 * (close / previous - 1) * rng.choice((1, -1))
                                                        + rng.gauss(0, 0.02))))
                for months, expiry_day in ((0, expiry), (1, next_expiry)):
                    share = 0.8 if months == 0 else 0.2
                    fo_lines.append(udiff_line(
                        day, "FO", "STF", name, expiry=expiry_day, o=open_, h=high, l=low, c=close * (1.002 + months * 0.004),
                        prev=previous, underlying=close, oi=int(oi[name] * share), volume=volume // 100,
                    ))
        nifty *= 1 + sum(moves) / len(moves)
        vix = max(9.0, vix * math.exp(rng.gauss(0, 0.04)))
        cm = root / f"sec_bhavdata_full_{day:%d%m%Y}.csv"
        write_cm_full(cm, cm_lines)
        index = root / f"ind_close_all_{day:%d%m%Y}.csv"
        write_index(index, [index_line("Nifty 50", day, nifty, nifty * 1.004, nifty * 0.996, nifty),
                            index_line("India VIX", day, vix, vix, vix, vix)])
        files += [cm, index]
        if fo_lines:
            fo = root / f"BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv"
            write_udiff(fo, fo_lines)
            files.append(fo)
    return files


def _fair_day(rng, previous: float, volatility: float) -> tuple[float, float, float, float]:
    """One session of a martingale, stepped so that touching a price predicts nothing."""
    def move(price, sigma):
        return price * math.exp(rng.gauss(-sigma * sigma / 2, sigma))
    path = [move(previous, volatility / 3)]
    step = volatility * math.sqrt((1 - 1 / 9) / 24)
    for _ in range(24):
        path.append(move(path[-1], step))
    return path[0], max(path), min(path), path[-1]


def _last_thursday(day: date) -> date:
    following = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    last = following - timedelta(days=1)
    while last.weekday() != 3:
        last -= timedelta(days=1)
    return last if last >= day else _last_thursday(following)


_SECTORS = ("Demo Banks", "Demo IT", "Demo Pharma", "Demo Energy", "Demo Autos", "Demo Consumer")


def run_demo(output, *, seed: int = 11) -> dict:
    """Generate a market, backtest it, decide on the last session and write the results."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.mkdir(mode=0o700, exist_ok=False)
    try:
        return _run(output, seed)
    except BaseException:
        shutil.rmtree(output, ignore_errors=True)
        raise


def _run(output: Path, seed: int) -> dict:
    with tempfile.TemporaryDirectory() as folder, closing(open_market_db(output / "market.sqlite3")) as db:
        source = Path(folder)
        start, days = date(2025, 6, 2), 280
        files = generate_market(source, symbols=36, days=days, fo_symbols=12, seed=seed, start=start, prefix="DEMO", fair=True)
        members = source / "ind_nifty500list.csv"
        write_index_members(members, [(f"DEMO{i:02d}", _SECTORS[i % len(_SECTORS)]) for i in range(36)])
        ban = source / "fo_secban.csv"
        last = weekdays(start, days)[-1]
        write_ban(ban, last, ["DEMO05"])
        lists = source / "surveillance.csv"
        lists.write_text(f"list,symbol,stage,from_date,to_date\nASM,DEMO07,1,{last},\nGSM,*,,{last},{last}\n", encoding="utf-8")
        import_market_batch(db, [*files, members, ban, lists])
        sessions = trading_dates(db, "0001-01-01", "9999-12-31")
        end = sessions[-30]  # Every trade must have closed before the decision date.
        result = run_backtest(db, sessions[120], end)
        scorecard = build_scorecard(result, data_fingerprint(db, sessions[120], result["period"]["data_through"]))
        atomic_json(output / "scorecard.json", scorecard)
        price = db.execute("SELECT symbol, close FROM bars WHERE trade_date = ? AND symbol IN ('DEMO01', 'DEMO08') "
                           "ORDER BY symbol", (sessions[-1],)).fetchall()
        holdings = output / "holdings.csv"
        holdings.write_text("symbol,quantity,average_price,stop\n" + "".join(
            f"{row['symbol']},{max(1, int(60_000 / row['close']))},{row['close'] * 0.97:.2f},{row['close'] * 0.93:.2f}\n"
            for row in price), encoding="utf-8")
        results_day = (last + timedelta(days=4)).isoformat()
        (output / "events.csv").write_text(f"symbol,date,type\nDEMO03,{results_day},RESULTS\n", encoding="utf-8")
        decision = decide(db, sessions[-1], scorecard=scorecard, holdings=load_holdings(holdings), cash=400_000.0,
                          events={"DEMO03": {results_day: "RESULTS"}}, account_drawdown=0.0, min_symbols=30,
                          events_through=(last + timedelta(days=60)).isoformat())
    atomic_json(output / "decision.json", decision)
    (output / "decision.md").write_text("> SYNTHETIC DATA: generated by `stockex demo`, not a real market.\n\n"
                                        + to_markdown(decision), encoding="utf-8")
    (output / "decision.html").write_text(decision_html(decision, notice="Synthetic data generated by stockex demo. "
                                                        "These are not real companies or prices."), encoding="utf-8")
    proven = sorted(name for name, setup in scorecard["setups"].items() if setup["status"] == "PROVEN")
    return {
        "status": "OK", "synthetic": True, "output": str(output.resolve()), "as_of": decision["as_of"],
        "backtest_trades": len(result["trades"]), "proven_setups": proven, "counts": decision["counts"],
        "open": str((output / "decision.html").resolve()),
        "note": "These generated prices have no edge to find, so a sound harness should almost never say ENTER. Import "
                "real NSE files to use the same steps on the market.",
    }

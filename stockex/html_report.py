"""A decision as one self-contained HTML page.

The page has no scripts and loads nothing. Every value is escaped because
symbols, event names and catalysts come from imported files, and the content
security policy blocks anything that escaping could miss.
"""

from html import escape

_CSS = """
:root{--bg:#f7f7f4;--card:#fff;--ink:#1c1f23;--dim:#5d6570;--line:#dcdfe3;--pass:#0b6b43;--passbg:#e2f3ea;
--fail:#a02318;--failbg:#fbe7e4;--info:#4a5563;--infobg:#eceff2}
@media(prefers-color-scheme:dark){:root{--bg:#14171a;--card:#1d2125;--ink:#eceef0;--dim:#a3abb5;--line:#343a41;
--pass:#7fd8aa;--passbg:#16382a;--fail:#ff9f93;--failbg:#45211d;--info:#c2c9d1;--infobg:#2b3138}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 16px 64px}h1{font-size:1.6rem;margin:0 0 4px}
h2{font-size:1.15rem;margin:36px 0 12px}p{margin:0 0 8px;overflow-wrap:anywhere}.dim{color:var(--dim);font-size:.9rem}
.notice{background:var(--failbg);color:var(--fail);padding:10px 14px;border-radius:6px;margin:0 0 20px;font-weight:600}
.facts{display:flex;flex-wrap:wrap;gap:12px 36px;margin:20px 0;padding:0}.facts div{min-width:120px}
.facts dt{color:var(--dim);font-size:.85rem}.facts dd{margin:0;font-size:1.35rem;font-variant-numeric:tabular-nums}
.scroll{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:8px;margin-bottom:20px}
table{border-collapse:collapse;width:100%;font-size:.92rem;font-variant-numeric:tabular-nums}
th,td{padding:8px 12px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}tr:last-child td{border:0}
th{color:var(--dim);font-weight:600}.n{text-align:right}
details{background:var(--card);border:1px solid var(--line);border-radius:8px;margin:0 0 8px}
summary{cursor:pointer;padding:10px 14px}summary b{margin-right:8px}ul.gates{list-style:none;margin:0;padding:0 14px 12px}
.gates li{display:grid;grid-template-columns:76px 130px 1fr;gap:10px;padding:5px 0;border-top:1px solid var(--line);
font-size:.92rem}.tag{border-radius:4px;padding:1px 7px;font-size:.78rem;font-weight:700;text-align:center;
align-self:start}.PASS,.ENTER{background:var(--passbg);color:var(--pass)}.FAIL{background:var(--failbg);color:var(--fail)}
.INFO,.SKIPPED,.WATCH{background:var(--infobg);color:var(--info)}
@media(max-width:600px){.gates li{grid-template-columns:76px 1fr}.gates li span:last-child{grid-column:1/-1}}
"""


def _rupees(value) -> str:
    return f"₹{value:,.0f}"


def _table(headers: list[tuple[str, bool]], rows: list[list]) -> str:
    def cells(tag, values):
        return "".join(f'<{tag}{" class=n" if numeric else ""}>{escape(str(value))}</{tag}>'
                       for value, (_, numeric) in zip(values, headers))
    head = cells("th", [name for name, _ in headers])
    body = "".join(f"<tr>{cells('td', row)}</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _facts(items) -> str:
    return '<dl class="facts">' + "".join(
        f"<div><dt>{escape(name)}</dt><dd>{escape(value)}</dd></div>" for name, value in items) + "</dl>"


def _candidate(decision: dict) -> str:
    gates = "".join(
        f'<li><span class="tag {escape(g["status"])}">{escape(g["status"])}</span><span>{escape(g["gate"])}</span>'
        f'<span>{escape(g["detail"])}</span></li>' for g in decision["gates"])
    plan, failed = decision["plan"], len(decision["blockers"])
    summary = "All gates passed" if not failed else f"{failed} gate{'s' if failed != 1 else ''} failed"
    return (f'<details{" open" if decision["action"] == "ENTER" else ""}><summary>'
            f'<span class="tag {escape(decision["action"])}">{escape(decision["action"])}</span> '
            f'<b>{escape(decision["symbol"])}</b>{escape(decision["setup"])}'
            f'<span class="dim"> · trigger {plan["entry"]:,.2f}, stop {plan["stop"]:,.2f} · {summary}</span></summary>'
            f'<ul class="gates">{gates}</ul></details>')


def decision_html(report: dict, *, notice: str | None = None, to_do=()) -> str:
    """Render the output of ``decision.decide``."""
    parts = [f'<p class="notice">{escape(notice)}</p>' if notice else "",
             f"<h1>Decisions as of {escape(report['as_of'])}</h1>",
             f'<p class="dim">End-of-day data known at {escape(report["research_cutoff"])}</p>']
    if to_do:
        parts += ["<h2>To do</h2><ul>", *(f"<li>{escape(item)}</li>" for item in to_do), "</ul>"]
    if report["status"] == "BLOCKED":
        source = report["data_health"] if report["blocked_by"] == "DATA_HEALTH" else report["portfolio"]
        parts += [f'<p class="notice">Blocked by {escape(report["blocked_by"])}. No candidate was evaluated.</p>', "<ul>",
                  *(f"<li>{escape(item['code'])}: {escape(item['message'])}</li>"
                    for item in source["issues"] if item["severity"] == "BLOCK"), "</ul>"]
    else:
        parts += _body(report)
    parts.append(f'<p class="dim">Decision record {escape(report["decision_sha256"])}</p>')
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; "
            "base-uri 'none'; form-action 'none'\">"
            f"<title>STOCKEX decisions {escape(report['as_of'])}</title><style>{_CSS}</style></head><body><main>"
            + "".join(parts) + "</main></body></html>\n")


def _body(report: dict) -> list[str]:
    counts, after, book = report["counts"], report["budget"]["after"], report["portfolio"]
    parts = [_facts([("Enter", str(counts["ENTER"])), ("Watch", str(counts["WATCH"])), ("Avoid", str(counts["AVOID"])),
                     ("Market regime", report["regime"]["label"]),
                     ("Open risk if all fill", f"{after['open_risk_pct']:.2%} of equity")])]
    entries = [d for d in report["decisions"] if d["action"] == "ENTER"]
    if entries:
        orders = [d["order"] for d in entries]
        parts += ["<h2>Orders to place yourself</h2>", _table(
            [("Symbol", False), ("Shares", True), ("Buy above", True), ("Stop", True), ("T1", True), ("T2", True),
             ("Planned loss", True), ("Exit after", True)],
            [[d["symbol"], o["shares"], f"{o['trigger']:,.2f}", f"{o['stop']:,.2f}", f"{o['t1']:,.2f}", f"{o['t2']:,.2f}",
              _rupees(o["planned_loss"]), f"{o['time_stop_sessions']} sessions"] for d, o in zip(entries, orders)])]
    parts += [f"<p>{escape(item)}</p>" for item in report["warnings"]]
    parts.append("<h2>Candidates</h2>")
    parts += [_candidate(d) for d in report["decisions"]] or ["<p>No stock matched a setup.</p>"]
    if book["positions"]:
        parts += ["<h2>Holdings</h2>", _table(
            [("Symbol", False), ("Action", False), ("Value", True), ("Weight", True), ("Price", True), ("Stop", True),
             ("Open risk", True)],
            [[p["symbol"], p["action"], _rupees(p["value"]), f"{p['weight']:.1%}", f"{p['price']:,.2f}",
              f"{p['stop']:,.2f}" + ("" if p["stop_basis"] == "SUPPLIED" else " (assumed)"), _rupees(p["open_risk"])]
             for p in book["positions"]])]
    parts.append(f'<p class="dim">{escape(report["advisory"])}</p>')
    return parts

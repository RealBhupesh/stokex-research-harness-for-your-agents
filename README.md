# STOCKEX: Indian equity research, trading and private-equity deal OS

STOCKEX is an evidence-first research system for Indian equities, written in standard-library Python. It builds a point-in-time evidence base, tests short-term trading ideas walk-forward with statistics that refuse to credit luck, and underwrites buyouts with a three-statement LBO model. That model ships as a live-formula Excel workbook and an investment committee memo. Every number it produces can be traced and checked.

![Project Saffron IC memo: recommendation, valuation football field and value-creation bridge](assets/deal-engine-preview.png)

| Engine | What it answers | Run it |
| --- | --- | --- |
| **Private equity deal engine** | What can we pay, how do we finance it, and what breaks the deal? Covers the LBO, DCF, comps, covenants, debt capacity, Monte Carlo, an Excel model with native charts, and the IC memo. | `stockex deal-model examples/deals/project-saffron.json --out out/` |
| **Short-term research lab** | Has this setup actually worked, after costs and out of sample? Covers NSE importers, nine setups, the hard risk plan, a walk-forward backtester and the forward-test journal. | `stockex backtest` / `stockex scan` |
| **Point-in-time evidence store** | What did we know, and when? An append-only SQLite store queried at a cutoff. | `stockex packet` |

**Why the numbers can be trusted.**
- The deal workbook's 967 formulas are recomputed from the saved file by an independent evaluator. The 674 mapped cells must equal the Python engine, and LibreOffice recalculation is checked the same way.
- Every period's balance sheet balances, sources equal uses, and the value-creation bridge reconciles to the cent.
- A trading setup counts as `PROVEN` only with a multiple-testing-corrected bootstrap bound above zero.
- The test suite runs on Python 3.10 to 3.14.

New here? Read the [project brief](docs/project-overview.md). It covers the design principles, the decisions worth defending, how correctness is checked, and the limits.

> Created 12 September 2026 and extended through December 2026. This is a reusable research system, not a current stock recommendation or an empirically proven trading strategy. The Project Saffron company and all its figures are fictional.

## Start
Install the executable harness with Python 3.10 or later:

```bash
python3 -m venv /tmp/stockex-venv
/tmp/stockex-venv/bin/python -m pip install .
/tmp/stockex-venv/bin/stockex --help
```

The runtime uses the Python standard library. The wheel contains the executable
`stockex` and arithmetic helper modules; use this repository for the research
skills, templates, reference documents and schemas. See the
[production operations guide](docs/production-operations.md) for batch ingestion,
data gates, verified backups, exit codes and remaining deployment requirements.

For coding agents, the [auditable research interface](docs/agent-research.md)
freezes cited evidence, validates five specialist reports and an independent
skeptical review, and writes a replayable result bundle:

```bash
stockex research-synthesize research-input.json --out /data/research-run-001
stockex research-verify /data/research-run-001
```

An optional [read-only Upstox adapter](docs/upstox-data.md) imports daily candles
with raw response provenance and retrieval-based availability. It remains
experimental: strict research blocks unverified provider price-adjustment bases.
No broker order execution is included.

Open `SKILL.md` in an assistant with web browsing and file access, or upload this complete folder/archive and instruct it to use the workflow. Read `QUICKSTART.md` for request examples. Skills supply instructions; they cannot grant market-data subscriptions or carry themselves automatically into every future conversation.

> [!WARNING]
> This repository is a research and decision-support harness, not investment advice, a broker, a portfolio manager or a guarantee of returns. It is not SEBI-registered and it does not execute trades. Verify every current fact yourself before risking money.

![STOCKEX, evidence-first Indian equity research](assets/stockex-hero.jpg)

STOCKEX is an evidence-first Indian equity research operating system for conservative, compounding, tactical, event-driven, asymmetric and aggressive short-term (1–10 trading day) mandates. It gives an agent the checklists a buy-side analyst and a professional short-term trader actually use, and code that computes the signals from NSE end-of-day files, measures which setups have worked, and ranks today's candidates with a full risk plan.

The package includes an orchestrator, thirteen specialist skills, a private equity deal engine (LBO, DCF, comps, live-formula Excel model and IC memo), an analyst playbook, a short-term trading playbook, an Indian market calendar, KPIs for 22 sectors, NSE market-data importers, nine coded short-term setups, a walk-forward backtester, fifteen gated analyst stages, world-to-stock intelligence, price-move attribution, a point-in-time evidence room, financial normalization, driver forecasting, variant perception, catalyst underwriting, management and relationship analysis, multi-layer risk detection, legal-credit review, portfolio opportunity cost, execution simulation, adversarial IC review, thesis monitoring, calibration, a reusable deep-research prompt and deterministic validators. All wording and code here is original. Linked third-party reports are sources, not redistributed assets or permission to redistribute market data.

```mermaid
flowchart TD
 A[Mandate and universe] --> B[Evidence room]
 B --> C[World and price attribution]
 C --> D[Business, forecast and valuation]
 D --> E[Risk, catalysts and execution]
 E --> F[Adversarial IC]
 F --> G{All gates pass?}
 G --> H[Conditional research candidate]
 G --> I[Wait, reject or insufficient data]
 H --> J[Monitoring and calibration]
```

## File map
- `assets/stockex-hero.jpg`: repository hero and social cover image.
- `SKILL.md`: workflow entry point.
- `skills/`: screening, evidence room, market intelligence, swing research, momentum trading (1–10 days), private equity deals, fundamentals, variant perception, valuation, risk, skeptical review, investment committee and thesis monitoring.
- `references/analyst-playbook.md`, `references/short-term-playbook.md`, `references/india-market-calendar.md`, `references/sector-kpis.md`: what expert analysts and traders check, the catalysts that move Indian stocks over days, recurring event dates and sector lead indicators.
- `stockex/market/`: importers and point-in-time queries for NSE bhavcopy (with delivery), UDiFF CM/F&O bhavcopy, index closes, bulk/block deals, the F&O ban list and ASM/GSM lists.
- `stockex/signals/`: indicators, F&O positioning (OI quadrant, rollover, PCR, IV), market regime, nine named setups, the hard risk plan and the scanner.
- `stockex/deals/`: deal case validation, three-statement projection, LBO, WACC/DCF/comps, scenario and breakeven analysis, a dependency-free .xlsx writer with an independent formula evaluator, the Excel model builder and the IC memo.
- `examples/deals/`: the illustrative Project Saffron case and its generated workbook, memo and results.
- `docs/project-overview.md`: the one-page project brief.
- `stockex/backtest/`: walk-forward backtester, statistical tests behind PROVEN, frozen setup scorecards and the forward-test journal.
- `references/accuracy-controls.md`: corporate-action adjustment, the journal, the statistics behind PROVEN, execution realism, sectors, announcements and the walk-forward model.
- `references/`: gated research rules for evidence, world drivers, attribution, normalization, forecasts, expectations, catalysts, management, relationships, risks, legal-credit, portfolio, execution and calibration.
- `prompts/deep-stock-research.md`: portable full-research prompt that delays opinion until the evidence, charts, risk register and adversarial review are complete.
- `templates/`: trade ideas, intake, evidence ledger, financial worksheet, shortlist, recommendation, risk register, market context, portfolio map, prediction record, monitoring, backtest report and decision journal.
- `stockex/analytics/finance_helpers.py`: transparent arithmetic, not a stock picker or a data collector.
- `stockex/analytics/decision_helpers.py`: return, expectations, acceleration, leakage, portfolio risk, market risk, liquidity, calibration and performance diagnostics.
- `stockex/analytics/market_intelligence.py`: benchmark, sector and peer-relative movement plus driver-materiality checks.
- `stockex/analytics/forecasting.py`: operating-driver bridges, estimate revisions, scenarios and guidance calibration.
- `stockex/analytics/decision_packet.py`: point-in-time, provenance, gate, contradiction, legal-credit, sizing and speculative-control validation.
- `stockex/analytics/portfolio_execution.py`: opportunity cost, friction, exit capacity and loss-budget sizing.
- `stockex/analytics/calibration.py`: sourced thesis transitions, forecast error and process diagnostics.
- `schema/decision-packet.schema.json`: machine-readable packet contract.
- `references/design-decisions.md`: records which proposed features were included, limited or excluded and why.

## Offline point-in-time evidence store

The first executable release is an offline local SQLite evidence store. It
accepts supplied JSONL records and does not scrape exchanges, download data,
or guarantee source authenticity or dataset completeness. Initialize and use
it with commands such as:

```bash
python -m stockex.cli init research.sqlite3
python -m stockex.cli ingest research.sqlite3 evidence.jsonl
python -m stockex.cli packet research.sqlite3 INE000A01001 --cutoff 2026-06-01T10:00:00+05:30
python -m stockex.cli integrity research.sqlite3
```

The packet command selects only records available by the supplied cutoff. The
integrity command checks internal database consistency; a valid result does not
prove that the supplied evidence is authentic, complete or investment-grade.
Keep runtime databases and generated packets outside the repository.
Use a separate SQLite file for market data: the market and evidence stores have
different corporate-action contracts, and opening one as the other is rejected.

## Private equity deal engine (LBO, DCF, comps, IC memo)

One command turns a deal case into an investment committee package: an integrated three-statement model, a full LBO, a DCF with a WACC build-up, trading comps and precedent transactions, downside tests, a live-formula Excel workbook and an IC memo.

```bash
python -m stockex.cli deal-model examples/deals/project-saffron.json --out deal-output/
```

The committed example, [Project Saffron](examples/deals/project-saffron/ic-memo.md), is a fictional take-private of an NSE-listed packaged-foods company. Open [its workbook](examples/deals/project-saffron/model.xlsx) in Excel and switch the case selector on `Inputs`: the statements, debt schedule, covenants and returns all recalculate.

- **Integrated and checked.** Sources equal uses. The balance sheet balances and cash ties in every year, and the value-creation bridge reconciles to the equity gain.
- **Excel equals the engine.** Every formula in the saved workbook (over 900) is recomputed from the inputs by an independent evaluator and must match the Python engine. The tests also have LibreOffice recalculate it from scratch whenever LibreOffice is installed.
- **Native Excel charts.** The Football sheet carries a football field and a value-creation waterfall that redraw when the model recalculates.
- **Downside first.** The model reports:
  - the exit multiples for 1.0x, 2.0x and the hurdle;
  - the EBITDA shortfall before a covenant breach and before cash runs out;
  - debt capacity, the most leverage the base and downside cases carry without a covenant breach;
  - the maximum bid, the lower of the base-case hurdle price and the downside capital-preservation price;
  - a seeded Monte Carlo of outcomes.
- **India-specific structure.** The memo covers:
  - HoldCo NCD acquisition finance;
  - HoldCo interest that is deductible only after the HoldCo–OpCo merger (India has no tax consolidation);
  - the s.94B interest cap with carry-forward;
  - the 25.17% tax regime;
  - SEBI open-offer and delisting thresholds;
  - Companies Act s.67 limits on debt push-down.
  All of these are flagged for counsel to confirm.
- **Point-in-time.** `--from-store` fills historicals from the evidence store as of a cutoff, with the observation and source behind every figure.

Method, conventions and limits are in [deal modelling](references/deal-modeling.md). The agent workflow is in the [PE deal skill](skills/india-private-equity-deal/SKILL.md).

## Aggressive short-term mode (1–10 trading days)

Use the `AGGRESSIVE_SHORT_TERM` mandate ([momentum trading skill](skills/india-momentum-trading/SKILL.md)) when you want stocks that could move over the next few sessions. It is served directly rather than pushed to "reframe", and every pick carries an entry trigger, stop, T1/T2, time stop and position size. Illiquid, BE/BZ-series, ASM/GSM/ESM and F&O-ban names are blocked. F&O data is used only as a signal; the harness never suggests futures or options trades.

1. Download NSE end-of-day files for at least 12–18 months: the full bhavcopy with delivery, the F&O UDiFF bhavcopy, the index close file and bulk/block deals. Add the corporate-actions file (splits and bonuses), an index constituent list such as `ind_nifty500list.csv` (sectors) and corporate announcements (catalysts). The file list and where to find them are in [tools](references/tools.md). Downloads are manual or done by an agent's browser; nothing here scrapes NSE.
2. Import them and check coverage:

   ```bash
   python -m stockex.cli market-import market.sqlite3 downloads/*.csv
   python -m stockex.cli market-status market.sqlite3
   python -m stockex.cli market-health market.sqlite3 --as-of 2026-09-22 --min-symbols 100 --min-history 61
   ```

3. Measure which setups have actually worked, on a period that ends before the day you want to scan:

   ```bash
   python -m stockex.cli backtest market.sqlite3 --from 2025-10-01 --to 2026-07-31 --capital 500000 --out scorecard.json
   ```

4. Scan the latest session and rank candidates, recording the picks in the forward-test journal:

   ```bash
   python -m stockex.cli scan market.sqlite3 --as-of 2026-09-22 --capital 500000 --risk-per-trade 0.01 --scorecard scorecard.json --strict-data --min-symbols 100 --journal --format md
   ```

5. As new sessions arrive, score the journal. Live results are the real test of a setup or judge:

   ```bash
   python -m stockex.cli journal-update market.sqlite3 --as-of 2026-10-09
   python -m stockex.cli journal-report market.sqlite3
   ```

The scanner looks for these setups: 52-week breakouts, base breakouts after volatility contraction, pullbacks in uptrends, futures long buildup and short covering, delivery accumulation, bulk/block-deal follow-through, earnings-gap drift, and relative-strength leaders in a weak market. Their exact default rules are listed in the [short-term playbook](references/short-term-playbook.md#scanner-map). A setup ranks as `PROVEN` only when its expectancy after costs is positive with statistical confidence. That means at least 30 trades, a lower confidence bound above zero from a bootstrap that resamples whole signal days with a correction for testing many setups, and positive results in most time folds. Everything else is labelled `UNPROVEN` and ranked below it. Prices are adjusted for splits and bonuses, costs include size-dependent market impact, and locked circuits block fills. A walk-forward model and, optionally, Jev act as measured trade filters. The details are in [accuracy controls](references/accuracy-controls.md). On random data the backtester measures no edge, which is the point: it only credits a setup that has earned it on your data. Add `--events events.csv` (`symbol,date,type`) to label results or other catalysts, and always verify the catalyst from the primary filing before acting.

Add `--jev` to both `backtest` and `scan` to use TypeSafe AI's Jev as a meta-labeling filter. Jev judges each candidate from an anonymized state (no symbols, dates or prices). The backtest measures whether its probabilities beat each setup's base rate, and only a `PROVEN` Jev may filter or re-rank picks. See [Jev meta-labeling](references/jev-meta-labeling.md).

The scorecard's signal period **and outcome data-through date** must both precede
the scan date; overlapping or undated scorecards are rejected before any judge
calls. `market-import` now commits all supplied files together or rolls the whole
batch back. It records file hashes, normalized import settings and skipped-row
counts. Changing option retention can reprocess the same file; changing its
availability timestamp is rejected. Existing pre-v3 import ledgers remain intact,
but their unknown settings cannot be reconstructed; the first reimport records
the supplied settings in the new audit table. Rebuild from source files if the
original settings are uncertain.

## Optional Jev evidence triage

`python -m stockex.cli jev-triage` sends each cutoff-valid packet source (and an
optional text excerpt) to TypeSafe AI's Jev decision model with a fixed,
versioned question bank. It returns calibrated judgments on source class, fact
versus claim, materiality, restatement and whether store conflicts are
substantive, plus a review queue of low-confidence or suspicious items. It
needs `TYPESAFE_API_KEY`, uses only the Python standard library and is
advisory: it never changes evidence, gates or decisions. See
[Jev triage](references/jev-triage.md).

No connected Indian live feed was tested when this package was created. The
offline store and scripts validate supplied data and do not fetch prices,
filings or news. Public official pages and documentation were researched.
Thresholds, weights, catalyst classifications and regime labels are research
hypotheses, not SEBI requirements or backtested alpha. The included helpers
evaluate supplied point-in-time records; they do not supply a clean historical
dataset. Operational and tax rules must be refreshed when used. Research
cannot make an equity suitable for a fixed near-term liability simply because
it has the highest score.

## Important warnings and limitations

Read these before using the harness with real money:

- **No guaranteed outcome:** A research candidate can lose part or all of its value. The workflow cannot predict prices, eliminate uncertainty or guarantee a stop, target, exit price or maximum loss.
- **Not financial advice:** Outputs are educational research. Suitability depends on your finances, objectives, taxes, legal position and ability to bear loss. Consult a qualified SEBI-registered investment adviser for personal advice.
- **No live-data promise:** The package has no authenticated Indian live feed. Quotes may be delayed, end-of-day or stale. Refresh price, volume, corporate actions, filings, news, taxes, settlement and trading restrictions immediately before acting.
- **Evidence can be incomplete:** A missing, amended, inaccessible or contradictory annual report, result, announcement, ownership record or price series must produce `INSUFFICIENT DATA` or `WATCH`. Never fill gaps with guesses.
- **Point-in-time matters:** Do not use today's universe, financial data or revised filings to claim a historical backtest. Preserve publication and availability timestamps, adjustments and historical index membership.
- **Risk metrics are not worst-case loss:** Volatility, beta, drawdown, historical VaR and CVaR are backward-looking and window-sensitive. Gaps, overnight news, lower circuits, ASM/GSM restrictions, suspensions and illiquidity can create losses larger than the modelled result.
- **Liquidity is conditional:** Days-to-exit estimates depend on traded value and a participation assumption. They are not execution guarantees. Check spread, depth, free float, price bands, circuit history, trade-to-trade, SME status and surveillance measures.
- **Stops can fail:** A stop-loss may execute at a materially worse price or not execute during a gap or locked circuit. For long-term ownership, use thesis and stress-loss limits rather than assuming a tight technical stop.
- **Formulas are fragile:** DCF, reverse DCF, Graham, Altman, Beneish, Piotroski, CAGR and other formulas are diagnostics with domain and accounting limitations. They are not buy signals, and a formula designed for one sector may be invalid for another.
- **Technical analysis is context:** Charts and indicators describe past price and volume behaviour. Moving averages, support, resistance, ATR, relative strength and momentum do not establish business quality or future direction.
- **News and perception are not proof:** Headlines, social posts, analyst commentary, famous-investor references and fund holdings may be stale, indirect, misidentified or already priced in. Verify legal entities and dated primary disclosures. A holder is not an endorsement.
- **No invented consensus:** If analyst estimates, guidance, ownership or a catalyst cannot be verified, report the gap. Do not convert headline counts or sentiment into a probability.
- **Sizing requires context:** Personalized rupee sizing requires capital, current holdings, approved risk limits, liquidity and loss tolerance. Without them, the harness must show formulas and scenarios only. Do not use its illustrative defaults as personal advice.
- **Short-term setups fail often:** Even a setup with positive measured expectancy loses on many individual trades, and past expectancy can disappear when the market regime changes. The scanner's ranking is not a probability of profit.
- **Backtests can mislead:** Supplied backtests are vulnerable to look-ahead bias, survivorship bias, selection bias, missing delisted stocks, execution slippage, costs, taxes and regime change. A passing backtest is not evidence of future alpha.
- **Research is not order authorization:** Do not provide passwords, API keys or session tokens. The workflow does not authorize a broker connection, order placement, leverage or derivatives trade.
- **Current law wins:** SEBI, NSE, BSE, RBI, tax, settlement, margin and corporate-action rules can change. Check the current official rule and your broker's terms before acting.

If any warning changes the decision, the correct outcome is `WATCH`, `REJECT` or `INSUFFICIENT DATA`, not a forced recommendation.

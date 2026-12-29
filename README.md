# STOCKEX: research and decision harness for Indian equities

STOCKEX turns NSE end-of-day files and company evidence into decisions you can check. It measures whether a trading setup has worked after costs, sizes trades against your portfolio, underwrites buyouts, and lets AI agents use all of it through read-only tools. It is standard-library Python with no runtime dependencies.

> [!WARNING]
> This is a research tool, not investment advice. It is not SEBI-registered, it places no orders, and it cannot promise returns. Read the [limitations](#important-warnings-and-limitations) before risking money.

![STOCKEX, evidence-first Indian equity research](assets/stockex-hero.jpg)

## Try it in a minute

You need Python 3.10 or later. The demo runs offline on generated prices:

```bash
python3 -m venv .venv
```

```bash
.venv/bin/python -m pip install .
```

```bash
.venv/bin/stockex demo --out stockex-output/demo
```

Open `stockex-output/demo/decision.html`. It shows each candidate with every gate it passed or failed. Demo prices are a fair random walk with no edge to find, so expect no `ENTER`.

The commands below assume `stockex` is on your `PATH`, for example after `source .venv/bin/activate`.

## What it does

| Part | Question it answers | Command |
| --- | --- | --- |
| [Decision engine](docs/decisions.md) | Should I enter this trade, at what size, and what stops me? | `stockex decide` |
| [Short-term lab](#short-term-trading-110-days) | Has this setup worked, after costs and out of sample? | `stockex backtest`, `stockex scan` |
| [Portfolio risk](docs/decisions.md#portfolio-risk) | What can my holdings lose, and how fast can I exit? | `stockex portfolio-risk` |
| [Costs](docs/decisions.md#costs) | What does this trade cost in taxes and charges? | `stockex costs` |
| [Agent tools](docs/agents.md) | How does my AI agent use this safely? | `stockex mcp` |
| [Research committee](docs/agents.md#research-committee) | Do five specialists and a skeptic accept the evidence? | `stockex committee` |
| [Deal engine](#private-equity-deal-engine-lbo-dcf-comps-ic-memo) | What can we pay for this company, and what breaks the deal? | `stockex deal-model` |
| [Evidence store](#point-in-time-evidence-store) | What did we know, and when? | `stockex packet` |

## Why the results can be checked

- **No look-ahead.** Every record carries the time it became available, and every query takes a cutoff.
- **Luck is not credited.** A setup is `PROVEN` only with at least 30 trades, a lower confidence bound above zero after correcting for multiple tests, and stable results over time. On 400 generated markets with no edge, 4 (1%) produced a `PROVEN` setup, against a 5% design limit.
- **Missing data blocks.** A gate with no input fails. It never passes by default.
- **AI has to earn its vote.** Jev and the built-in model affect a trade only after they beat the base rate out of sample. The LLM committee cannot approve anything the deterministic gate rejects.
- **The Excel model is recomputed.** An independent evaluator recalculates the deal workbook's 967 formulas and must match the Python engine.

The short-term lab has been tested on generated data in NSE's file formats, not yet on a long history of real files. Its verdicts mean something only once you run it on yours.

```mermaid
flowchart LR
 A[NSE files] --> B[Data health]
 B --> C[Scan for setups]
 C --> D{Decision gates}
 S[Scorecard from backtest] --> D
 J[Jev and model, if PROVEN] --> D
 P[Your holdings and limits] --> D
 D --> E[ENTER with order]
 D --> W[WATCH with reasons]
 E --> F[Forward-test journal]
 F --> D
```

## Short-term trading (1–10 days)

The whole routine is one command. Create a private folder, add NSE end-of-day files and your holdings, then run it each evening:

```bash
stockex daily my-desk --init
```

```bash
stockex daily my-desk
```

It imports new files, scores earlier picks, decides on the newest session, records the picks and writes a page to read. It also lists anything missing or out of date. [The daily routine](docs/daily.md) covers setup.

To run the steps yourself:

1. Download NSE end-of-day files for at least 12–18 months: the full bhavcopy with delivery, the F&O UDiFF bhavcopy, index closes, bulk and block deals, and the ASM/GSM and F&O ban lists. Add corporate actions, an index constituent list and announcements. [Tools](references/tools.md) lists where to find each. STOCKEX does not scrape NSE.
2. Import them and check coverage:

   ```bash
   stockex market-import market.sqlite3 downloads/*.csv
   ```

   ```bash
   stockex market-health market.sqlite3 --as-of 2026-09-22 --min-symbols 100 --min-history 61
   ```

3. Measure the setups on a period that ends well before the day you want to trade:

   ```bash
   stockex backtest market.sqlite3 --from 2025-10-01 --to 2026-07-31 --capital 500000 --out scorecard.json
   ```

4. Decide on the latest session. `events.csv` holds `symbol,date,type` rows for upcoming results:

   ```bash
   stockex decide market.sqlite3 --as-of 2026-09-22 --cash 500000 --scorecard scorecard.json --events events.csv --events-through 2026-10-31 --account-drawdown 0 --min-symbols 100 --format md
   ```

5. Record picks before their outcome is known, then score them as sessions pass. This is the real test of a setup:

   ```bash
   stockex scan market.sqlite3 --as-of 2026-09-22 --capital 500000 --scorecard scorecard.json --journal --format md
   ```

   ```bash
   stockex journal-update market.sqlite3 --as-of 2026-10-09
   ```

   ```bash
   stockex journal-report market.sqlite3
   ```

There are nine setups: 52-week breakouts, base breakouts, pullbacks in uptrends, futures long buildup and short covering, delivery accumulation, deal follow-through, earnings-gap drift, and relative-strength leaders in a weak market. The [short-term playbook](references/short-term-playbook.md#scanner-map) has their exact rules, and [accuracy controls](references/accuracy-controls.md) explains the statistics, price adjustment and execution model. Illiquid, BE/BZ-series, ASM/GSM/ESM and F&O-ban names are blocked. F&O data is a signal only; STOCKEX never suggests futures or options trades.

### Jev, the System One decision model

Add `--jev` to `backtest`, `scan` and `decide` to have TypeSafe AI's Jev judge each candidate from an anonymised state with no symbols, dates or prices. It needs `TYPESAFE_API_KEY`. The backtest measures whether its probabilities beat each setup's base rate, and only a `PROVEN` Jev can filter picks. See [Jev meta-labelling](references/jev-meta-labeling.md) and [Jev evidence triage](references/jev-triage.md).

## Private equity deal engine (LBO, DCF, comps, IC memo)

One command turns a deal case into an investment committee package: an integrated three-statement model, a full LBO, a DCF with a WACC build-up, trading comps and precedent transactions, downside tests, a live-formula Excel workbook and an IC memo.

```bash
stockex deal-model examples/deals/project-saffron.json --out deal-output/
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

## Point-in-time evidence store

An append-only SQLite store that answers what was known at a cutoff. You supply the records as JSONL:

```bash
stockex init research.sqlite3
```

```bash
stockex ingest research.sqlite3 evidence.jsonl
```

```bash
stockex packet research.sqlite3 INE000A01001 --cutoff 2026-06-01T10:00:00+05:30
```

```bash
stockex integrity research.sqlite3
```

A valid integrity result shows the database is consistent. It does not show that the evidence is authentic or complete. Keep market data in a separate file, because the two schemas differ. An optional, experimental [Upstox adapter](docs/upstox-data.md) imports daily candles read-only.

## Research workflow for assistants

[SKILL.md](SKILL.md) and thirteen specialist skills guide an assistant through a full study: evidence, market attribution, forecasts, valuation, risk, adversarial review and monitoring. Install them as a Claude Code plugin ([how](docs/agents.md#skills)) or give the folder to another assistant. [QUICKSTART.md](QUICKSTART.md) has requests you can reuse.

## Documentation

| Document | Covers |
| --- | --- |
| [Daily routine](docs/daily.md) | One folder and one command for each trading day |
| [Decisions](docs/decisions.md) | Gates, portfolio limits, costs |
| [Agents](docs/agents.md) | MCP server, committee, skills |
| [Operations](docs/production-operations.md) | Import contracts, data gates, backups, exit codes |
| [Research gate](docs/agent-research.md) | Report format and replayable bundles |
| [Analytics helpers](docs/analytics.md) | Standalone calculators |
| [Project brief](docs/project-overview.md) | Design and reasoning |
| [Design decisions](references/design-decisions.md) | What was included, limited or left out |
| [AGENTS.md](AGENTS.md) | Rules for changing the code |

## Important warnings and limitations

Read these before using the harness with real money:

- **No guaranteed outcome:** A research candidate can lose part or all of its value. The workflow cannot predict prices, eliminate uncertainty or guarantee a stop, target, exit price or maximum loss.
- **Not financial advice:** Outputs are educational research. Suitability depends on your finances, objectives, taxes, legal position and ability to bear loss. Consult a qualified SEBI-registered investment adviser for personal advice.
- **No live-data promise:** The package has no live Indian feed. Quotes may be delayed, end-of-day or stale. Refresh price, volume, corporate actions, filings, news, taxes, settlement and trading restrictions immediately before acting.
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

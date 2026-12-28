# STOCKEX: project brief

STOCKEX is an evidence-first research system for Indian equities. It is written in standard-library Python and backed by an automated test suite.
It has four engines:

| Engine | Question it answers | Where |
| --- | --- | --- |
| Point-in-time evidence store | "What did we know, and when?" | `stockex/store/` |
| Short-term research lab | "Has this trading setup actually worked, after costs, out of sample?" | `stockex/market/`, `stockex/signals/`, `stockex/backtest/` |
| Decision engine | "Should I enter this trade, given my evidence and my book?" | `stockex/decision.py`, `stockex/portfolio/` |
| Private equity deal engine | "What can we pay for this company, how should it be financed, and what breaks the deal?" | `stockex/deals/` |

This page explains how the project was designed and why. It is the version to read before talking about it.

## Five principles behind every engine

1. **Point-in-time discipline.**
   - Every record carries when it became knowable.
   - Queries at a cutoff see only what was available at that cutoff.
   - In backtests, a stock split or an F&O ban list counts only from the date it was published.
   - A restatement published tomorrow cannot leak into today's model.
2. **Nothing counts until it is measured.**
   - A trading setup is labelled `PROVEN` only with all of the following:
     - at least 30 trades;
     - a bootstrap lower bound on expectancy above zero;
     - a multiple-testing correction;
     - stable results across time folds.
   - An AI judge (Jev, or the in-house logistic model) may filter trades only after it beats the base rate out of sample.
3. **Two independent implementations must agree.**
   - The deal engine computes every number in Python and writes an Excel model with live formulas.
   - A separate formula evaluator recomputes the saved workbook from its inputs and must match the engine: 674 cells on 967 formulas, to within 1e-6.
   - LibreOffice recalculates the file as a third check.
4. **Downside first.**
   - The deal memo leads with the maximum bid and with what breaks the deal, not with the upside.
   - The maximum bid is the lower of two prices:
     - the price that earns the hurdle IRR in the base case;
     - the price that still returns 1.0x in the downside case.
5. **Say what is not known.**
   - Illustrative figures are labelled as illustrative.
   - Regulatory points are listed for counsel to confirm, not stated as rules.
   - Each model's limits are written next to it.

## The deal engine in one walkthrough

```bash
python -m stockex.cli deal-model examples/deals/project-saffron.json --out deal-output/
```

Project Saffron is a fictional take-private of an NSE-listed packaged-foods company. All figures are invented.

| Item | Result |
| --- | --- |
| Entry | 13.8x LTM EBITDA |
| Debt | 4.0x, mostly HoldCo NCDs |
| Equity | 72% of the capitalisation |
| Base case | 20.1% IRR, 2.50x MOIC |
| Downside case | 1.05x MOIC |
| Probability-weighted | IRR of 18.8% on expected proceeds |

The recommendation is **approve with conditions**, and the memo shows why:
- **Price.** The offer (₹475) is ₹2 below the walk-away price (₹477). A strategic bidder at precedent multiples should not be chased.
- **Leverage.** The downside case carries 3.98x of debt without a covenant breach, against 4.0x structured. In practice the downside trips DSCR in year one, so the covenant package or the amortisation needs work.
- **Plan risk.** The standalone DCF (₹444) is below the offer: the return depends on delivering the plan, not on buying cheap. Only 46% of Monte Carlo paths clear the 20% hurdle.
- **Value source.** EBITDA growth creates about 90% of the equity gain. The exit multiple is assumed slightly below entry, so the return does not depend on a richer market.

Open `examples/deals/project-saffron/model.xlsx`:
- The case selector on Inputs (1 Base, 2 Upside, 3 Downside) switches every driver.
- The statements, debt schedule, covenants, returns, and the football-field and waterfall charts all recalculate.

## Design decisions worth defending

| Decision | Why |
| --- | --- |
| Interest on opening balances | No circular reference, so the model is auditable and the Excel twin needs no iterative calculation. At annual granularity the difference is small. |
| Acquisition debt at HoldCo, as NCDs from private credit | Indian banks have historically been restricted from funding share acquisitions, and ECB end-use rules bar borrowing to buy shares. Companies Act s.67 limits financial assistance by a public company until it is delisted or merged. |
| HoldCo interest not deductible before the merger | India has no tax consolidation, so HoldCo interest shields OpCo profit only after the two merge. The demo assumes the merger takes one year, which costs about ₹143 cr of tax shield. |
| s.94B interest cap with carry-forward | Debt guaranteed by, or owed to, non-resident associated enterprises is capped at 30% of tax EBITDA. The cap is applied per tranche. |
| DSCR after the working-capital build | Lenders size debt service on cash flow, and a growing consumer company absorbs working capital. |
| Terminal value normalised | In perpetuity, working capital grows at the terminal rate, not at the last plan year's rate. |
| Probability-weighted IRR on expected proceeds | Averaging scenario IRRs understates the expected return, because IRR is concave in proceeds. The memo shows both numbers. |
| Rule-based recommendation | The memo applies stated rules, so its verdict can be checked and argued with. Taste stays out of it. |

## How correctness is checked

- **Hand-worked cases.** Small textbook LBOs whose answers are worked by hand:
  - with and without a cash sweep;
  - PIK accretion;
  - the s.94B cap;
  - a covenant-breach year;
  - a revolver shortfall;
  - HoldCo interest before the merger.
- **Randomised cases.** Fifty randomised capital structures. In each, the balance sheet must balance, the revolver must stay within its commitment, and the sweep must run only after the revolver is repaid.
- **Independent recomputation.** The saved workbook is recomputed from its inputs and compared cell by cell with the engine. The comparison is repeated with the case selector and the sensitivity inputs changed.
- **Solver targets.** Each breakeven solver is checked to hit its target.
- **Reproducibility.** The Monte Carlo is reproducible from its seed.
- **Point-in-time leaks.** On the research side, tests cover leakage: future evidence, unpublished corporate actions, and expiry-day open-interest artefacts.

## Limits, and what I would build next

- **Data.** The deal case and comparables are supplied, not fetched. A real case needs annual-report figures loaded into the evidence store (`--from-store`) with sources.
- **Ownership.** The model assumes 100% ownership after delisting. The next step is a delisting-fails case: sponsor at 75–90%, HoldCo debt serviced by dividends that leak to minorities.
- **Granularity.** Periods are annual. Quarterly covenant testing and a stub period would matter for a real credit agreement.
- **Accounting.** There is no purchase-price allocation, deferred tax or lease accounting. Each is named in [deal modelling](../references/deal-modeling.md#limits) so its absence is visible.
- **Short-term lab.** It has been validated only on synthetic NSE-format data. Its statements about edge mean something only after it is run on 2–3 years of real files.

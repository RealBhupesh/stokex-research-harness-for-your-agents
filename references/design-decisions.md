# Decision-value filter

## Version 5.5 review fixes and deal-engine depth

- A full-codebase review found point-in-time and correctness bugs. Each was fixed with a regression test:
  - splits after a weekday holiday were not inferred;
  - reference files defaulted to import-time availability, so backtests ignored them;
  - expiry rolls produced fake open-interest swings;
  - scans skipped impact costs that backtests charged;
  - evidence packets listed fields that only appeared after the cutoff;
  - records accepted at ingest were never returned.
- HoldCo interest is deductible only from the merger year, because India has no tax consolidation and modelling the tax shield from day one overstates returns.
- DSCR now deducts the working-capital build, as lenders do. The DCF terminal year is normalised so working capital grows at the terminal rate.
- The probability-weighted IRR is the IRR of the expected proceeds. An average of scenario IRRs understates the expected return; the memo shows both.
- Added debt capacity: the most leverage each case carries without a covenant breach.
- Added native Excel charts (football field, waterfall). A deal team reads the picture before the table.
- Inputs the model could not honour are now coded validation errors rather than crashes or silent nonsense: non-positive LTM EBITDA, terminal growth at or above WACC, all-PIK structures, all-equity deals and large rollovers.

## Version 5.4 private equity deal engine

- Added an integrated deal engine (three statements, LBO, WACC, DCF, comps, precedents) because control and take-private decisions need financing, covenants and exit paths modelled together, not a standalone DCF.
- The Excel model is written with live formulas, and the tests recompute it independently (and in LibreOffice when available) against the Python engine, because a spreadsheet nobody has checked is the most common source of deal-model error.
- Interest accrues on opening balances to avoid circular references; a circularity switch was excluded because it hides errors and does not change the answer materially at annual granularity.
- The bid recommendation is rule-based and downside-first: the maximum bid is the lower of the base-case hurdle price and the downside capital-preservation price.
- Indian structuring points (SAST, delisting, acquisition finance, s.67, s.94B) are stated as items for counsel to confirm, not as rules the model enforces, because they change and depend on facts.
- Excluded: purchase-price allocation, deferred tax, leases, quarterly periods and dividend recaps. They are named in the limits so their absence is visible.

## Version 5.2 accuracy controls

- Back-adjusted prices for splits, bonuses and consolidations (from the corporate-actions file, or inferred from NSE's adjusted previous close), because raw bhavcopy prices create false breakouts and crashes.
- Raised the bar for PROVEN: a clustered bootstrap lower bound above zero with a Bonferroni correction, plus stability across time folds, because 30 positive trades across many tested setups is often luck.
- Added size-dependent market impact, circuit-locked fills and exits, and gap-loss statistics, so backtests do not assume perfect execution.
- Added a sector map (strength against industry and per-sector caps) and NSE announcements as point-in-time catalysts.
- Added a walk-forward logistic model as a transparent baseline meta-labeler that Jev must beat, with fixed ridge shrinkage rather than a per-run tuned value.
- Added a forward-test journal, because only live, frozen predictions are fully out of sample.

## Version 5.1 Jev meta-labeling

- Added Jev as a meta-labeler on short-term candidates because a calibrated second opinion on each setup instance can raise expectancy without replacing transparent rules.
- Jev sees an anonymized state (no symbols, dates, names or absolute prices) so backtests cannot reward memory of history.
- Jev influences ranking only when a backtest scorecard shows positive Brier skill against setup base rates, AUC above 0.55, at least 50 judged trades and higher filtered expectancy. Otherwise it is information only.

## Version 6.0 one decision and agent interfaces

- Added `stockex decide` because a ranked scan left the hardest step, combining evidence, judges, event risk and existing holdings, to the reader. Gates are ordered and a missing input fails, so an incomplete setup cannot produce an entry.
- Kept language models out of the trade decision. Jev and the logistic model give probabilities that can be scored out of sample; free-form model opinions cannot be.
- The LLM committee supplies judgement only. Code assigns identities, checks citations and applies the existing gate, so a persuasive but uncited argument cannot pass.
- The MCP server is read-only and takes its files at start-up. An agent reading hostile text should have nothing dangerous to call.
- Wrote the MCP server on the standard library to keep the package free of runtime dependencies. The committee uses the vendor's SDK as an optional extra, because authentication and retries are better maintained there.
- Moved `scripts/` into `stockex/analytics/`, so the helpers ship with the package under a name that cannot clash. Run them as `python -m stockex.analytics.finance_helpers`.
- Still excluded: order placement, derivatives recommendations, scraping, and any claim of an edge that has not been measured on the user's data.

## Version 5.0 short-term setups and market-data signals

- Added short-term and technical setups (`BREAKOUT_52W`, `BASE_BREAKOUT_VCP`, `PULLBACK_UPTREND`, `DELIVERY_ACCUMULATION`, `DEAL_FOLLOW_THROUGH`, `EARNINGS_GAP_DRIFT`, `RS_LEADER_IN_WEAK_TAPE`) and F&O-derived signals (`LONG_BUILDUP`, `SHORT_COVERING`, rollover, ban status). The v2 filter excluded unvalidated technical indicators. That condition is now met: the walk-forward backtester (`python -m stockex.cli backtest`) supplies out-of-sample evidence for each frozen setup definition.
- A setup without a measured edge (fewer than 30 scorecard trades, or non-positive expectancy) is labelled `UNPROVEN` and ranked below proven setups. It is never presented as an edge.
- F&O data is used as a positioning signal only. The harness does not recommend futures or options trades.
- NSE end-of-day files are imported from user or agent-browser downloads (`python -m stockex.cli market-import`). No scraping or automated retrieval is implemented.
- Added `AGGRESSIVE_SHORT_TERM` as a first-class mandate served by [momentum trading](../skills/india-momentum-trading/SKILL.md). The hard risk plan per pick replaces reframing, so an aggressive request gets a disciplined answer rather than a redirect.
- Added the [analyst playbook](analyst-playbook.md), [short-term playbook](short-term-playbook.md), [market calendar](india-market-calendar.md) and [sector KPIs](sector-kpis.md) so that agents apply specific Indian-market checks, sources and invalidation rules instead of generic reasoning.

## Version 3.0 institutional research OS

- Added a fifteen-stage gated workflow because independent components did not guarantee that evidence, forecasts, risk and the final action reconciled.
- Added world-to-stock transmission and benchmark-relative price attribution because finances alone cannot explain changing expectations, discount rates, flows or market structure.
- Preserved unexplained price residuals because temporal proximity between news and price does not prove causality.
- Added point-in-time packet validation, contradiction blocking and independent IC actions because a persuasive narrative or high score must not bypass a failed gate.
- Added driver forecasts, estimate revisions, management calibration and catalyst event trees because valuation must connect to operating assumptions and a recognition path.
- Added legal-credit, relationship, opportunity-cost and execution controls because theoretical upside can be dominated by refinancing, group exposure, alternatives, friction or inability to exit.
- Added frozen thesis transitions and a performance lab because a research process cannot improve if it rewrites predictions after outcomes.
- Kept data retrieval outside deterministic scripts. No authenticated live feed was configured or tested, so the package cannot claim automatic or continuous coverage.

## Version 2.1 risk and research depth

- Added a layered risk detector because a single composite risk score can hide an audit, liquidity, solvency or mandate failure.
- Added hard-stop gates, explicit UNKNOWN likelihood and residual-risk fields to avoid false numerical precision.
- Added backward-looking market-risk and liquidity-exit helpers. They are diagnostics only and carry limitations for gaps, circuits and regime change.
- Added a reusable deep-research prompt that requires primary filings, real chart data, competing narratives, risk detection and an adversarial review before opinion formation.

## Version 2.0 decision-value filter

Included because they change evidence quality or a measurable decision: point-in-time availability, reverse expectations, objective-return plausibility, factor interactions, earnings acceleration with base-effect checks, line-item forensic gates, exit/trap gates, portfolio exposure/covariance context, frozen predictions, walk-forward evaluation and calibration metrics.

Included only as contextual overlays: market regime observations, FPI/DII activity and catalyst freshness. They can alter scenarios, timing or limits, but they do not receive an automatic predictive score until validated.

Not implemented as decision scores:

- arbitrary catalyst half-life constants across all event types;
- headline sentiment or number of positive articles;
- opaque forensic or “manipulation probability” composites;
- famous-investor endorsement scores;
- automatic self-modification from recent winners and losers;
- regime probabilities without a frozen model and calibration;
- technical indicators that duplicate existing momentum information;
- an automated recommendation or monitoring claim without a configured data feed.

The harness may add these later only when there is point-in-time data, a precise definition, a causal or predictive hypothesis, out-of-sample evidence, and a clear rule for how the result changes an action. Complexity alone is not an improvement.

# Decisions, portfolio risk and costs

`stockex decide` turns every signal the harness has into one answer per stock:

- `ENTER`: every gate passed. The record includes the order to place yourself.
- `WATCH`: at least one gate failed. The record names each one.
- `AVOID`: a scan rule rejected the stock, for example an ASM listing or poor reward for the risk.

A missing input fails its gate. Without a scorecard, an event calendar and a recent surveillance list, nothing can be `ENTER`.

```bash
stockex decide market.sqlite3 --as-of 2026-09-22 --scorecard scorecard.json --events events.csv --holdings holdings.csv --cash 250000 --format html > decision.html
```

`--format` also takes `md` and `json`. The HTML page is self-contained, with no scripts or network requests.

## The gates

| Gate | Passes when |
| --- | --- |
| `EVIDENCE` | The setup is `PROVEN` in a scorecard at most 180 days old that measured the same trade rules |
| `LIVE_RECORD` | The forward-test journal is not losing. Informational below 20 trades |
| `JUDGES` | A `PROVEN` judge gave a usable opinion. Informational while no judge is `PROVEN` |
| `REGIME` | The market regime is known. `RISK_OFF` halves the risk budget |
| `CATALYST` | No catalyst is claimed, or the claimed one is verified |
| `EVENT_RISK` | No listed results or board meeting falls in the holding period |
| `SURVEILLANCE` | A surveillance or ban list no more than 10 days old was imported |
| `ACCOUNT` | The account is less than 10% below its peak (`--account-drawdown`) |
| `PORTFOLIO` | The position fits every portfolio limit |

Before any of these, the session's data must pass `market-health`, and every holding must have a price. Otherwise the run is `BLOCKED` with exit code 3.

**Judges.** Jev (TypeSafe AI's System One decision model, `--jev`) and the walk-forward logistic model are measured in the backtest. Neither affects a decision until its probabilities beat the setup's base rate out of sample. No language model takes part.

**Records.** `--out decision.json` stores the full record: gates, inputs, limits, the scorecard's hash and a hash of the record itself. `stockex decision-verify decision.json` detects later edits. It does not prove who made the record.

## Portfolio risk

`--holdings` takes a CSV with `symbol`, `quantity`, `average_price` and an optional `stop`. Common broker export headings such as `Instrument`, `Qty.` and `Avg. cost` also work.

```bash
stockex portfolio-risk market.sqlite3 --as-of 2026-09-22 --holdings holdings.csv --cash 250000
```

The report covers open risk to stops, position and sector weights, beta, one-day 95% and 99% VaR and expected shortfall, stress losses, days to exit, and an action for each holding. A holding without a stop is assumed to have one three ATRs away, and the report says so.

| Default limit | Value |
| --- | --- |
| Open risk | 6% of equity |
| One position | 20% |
| One sector | 35% |
| Positions | 10 |
| Correlation with a holding | 0.80 |

These are starting points, not validated optima. VaR and stress figures look backward, and a gap or locked circuit can lose more than a stop implies.

## Costs

```bash
stockex costs --price 1200 --shares 40 --exit-price 1260
```

This itemises STT, stamp duty, exchange and SEBI fees, GST and the depository charge, and gives the break-even exit price. The rates are in [costs.py](../stockex/market/costs.py) with their dates and sources. Charges change, so compare them with your contract note.

Trade plans use 45 bp for a round trip: about 22 bp of statutory charges plus an allowance for spread and slippage. They add the flat depository charge on each exit, which matters most for small positions.

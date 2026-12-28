# Decisions, portfolio risk and costs

`stockex decide` turns every signal the harness has into one answer per stock:

- `ENTER`: every gate passed. The record includes the order to place yourself.
- `WATCH`: at least one gate failed. The record names each one.
- `AVOID`: a scan rule rejected the stock, for example an ASM listing or poor reward for the risk.

A missing input fails its gate. Nothing can be `ENTER` without all of these:

- a scorecard (`--scorecard`);
- an event calendar and the date it is complete through (`--events`, `--events-through`);
- ASM and GSM lists imported or checked in the last 10 days;
- your cash or capital, and the account's current fall from its peak (`--account-drawdown`, 0 at a new high).

```bash
stockex decide market.sqlite3 --as-of 2026-09-22 --scorecard scorecard.json --events events.csv --events-through 2026-10-31 --holdings holdings.csv --cash 250000 --account-drawdown 0.03 --format html > decision.html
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
| `EVENT_RISK` | No listed results or board meeting falls in the holding period, and the calendar covers all of it |
| `SURVEILLANCE` | The ASM and GSM lists are each no more than 10 days old. An F&O ban list alone is not enough |
| `ACCOUNT` | Equity and drawdown were supplied, and the account is less than 10% below its peak |
| `PORTFOLIO` | The position fits every portfolio limit, and at its final size still meets the minimum reward/risk and keeps a positive edge after costs |

Before any of these, the session's data must pass `market-health`, and every holding must have a price. Otherwise the run is `BLOCKED` with exit code 3.

**Surveillance lists.** Import a CSV with `list,symbol,stage,from_date,to_date`. When you check a list and nothing on it changed, or it is empty, record that with a dated `*` row:

```text
list,symbol,stage,from_date,to_date
ASM,EXAMPLE,1,2026-09-22,
GSM,*,,2026-09-22,2026-09-22
```

**Account size.** A scorecard is measured at one account size. A smaller account pays the flat depository charge on fewer shares, so the decision subtracts that extra cost from the proven edge and refuses the trade if nothing is left.

**Judges.** Jev (TypeSafe AI's System One decision model, `--jev`) and the walk-forward logistic model are measured in the backtest. Neither affects a decision until its probabilities beat the setup's base rate out of sample. No language model takes part.

**Records.** `--out decision.json` stores the full record: gates, inputs, limits, the scorecard's hash and a hash of the record itself. `stockex decision-verify decision.json` detects later edits. It does not prove who made the record.

## Portfolio risk

`--holdings` takes a CSV with `symbol`, `quantity`, `average_price` and an optional `stop`. Common broker export headings such as `Instrument`, `Qty.` and `Avg. cost` also work.

```bash
stockex portfolio-risk market.sqlite3 --as-of 2026-09-22 --holdings holdings.csv --cash 250000
```

The report covers open risk to stops, position and sector weights, beta, one-day 95% and 99% VaR and expected shortfall, stress losses, days to exit, and an action for each holding. A holding without a stop is assumed to have one three ATRs away. One that already closed below its stop counts as a further three ATRs of risk until you exit it. The report says so in both cases.

| Default limit | Value |
| --- | --- |
| Open risk | 6% of equity |
| One position | 20% |
| One sector | 35%; stocks with no known sector share one limit |
| Positions | 10 |
| Correlation with a holding | 0.80; refused if it cannot be measured |

These are starting points, not validated optima. VaR and stress figures look backward, and a gap or locked circuit can lose more than a stop implies.

## Costs

```bash
stockex costs 1200 40 --exit 1260
```

This itemises STT, stamp duty, exchange and SEBI fees, GST and the depository charge, and gives the break-even exit price. The rates are in [costs.py](../stockex/market/costs.py) with their dates and sources. Charges change, so compare them with your contract note.

Trade plans use 45 bp for a round trip: about 22 bp of statutory charges plus an allowance for spread and slippage. They add the flat depository charge on each exit, which matters most for small positions.

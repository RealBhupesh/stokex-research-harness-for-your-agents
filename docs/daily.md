# The daily routine

`stockex daily` runs the short-term workflow from one private folder. It never places an order and never downloads anything.

## Set up once

```bash
stockex daily my-desk --init
```

This creates `settings.json`, `holdings.csv`, `events.csv`, `downloads/` and `reports/`.

1. Put 12–18 months of NSE end-of-day CSV files in `downloads/`. [Tools](../references/tools.md) lists them.
2. Fill in `settings.json`:

   | Setting | Meaning |
   | --- | --- |
   | `cash` | Rupees free to invest |
   | `peak_equity` | The highest cash plus holdings value the account has reached |
   | `account_as_of` | The day you last checked cash and `holdings.csv` |
   | `events_through` | The last day `events.csv` covers completely |
   | `risk_per_trade` | Share of the account risked on one trade. Default 0.01 |
   | `min_symbols` | Fewest stocks a session needs to count as complete. Default 500 |
   | `top` | Most candidates to judge. Default 10 |
   | `limits` | Overrides for the [portfolio limits](decisions.md#portfolio-risk) |

3. List your holdings and the upcoming results dates in the two CSV files.
4. Measure the setups on your data and account size:

   ```bash
   stockex daily my-desk --backtest
   ```

## Each trading day

After about 18:30 IST, add the day's files to `downloads/`, update your cash, holdings and `account_as_of`, and run:

```bash
stockex daily my-desk
```

It imports the new files, scores earlier picks, decides on the newest session, records the new picks and writes `latest.html`. The dated record in `reports/` is never overwritten.

Run it on the evening of the session. A pick recorded later is kept, but it does not count towards the live record, because its outcome may already have been known.

Run it with `--backtest` about once a month. A scorecard older than 180 days no longer counts as evidence.

## Reading the result

- `to_do` lists what is missing or out of date. Until you fix the inputs a decision needs, nothing is `ENTER`.
- Cash and holdings last checked more than 5 days before the session are treated as unknown.
- `weekdays_without_prices` lists recent weekdays with no data. Check that each was an exchange holiday, because a missing session distorts every indicator.
- One unreadable file stops the run, and nothing from that batch is imported.

[Decisions](decisions.md) explains each gate.

## Use it with an AI agent

```bash
claude mcp add stockex -- stockex mcp --workspace /path/to/my-desk
```

The server is read-only. It reads your settings when it starts, so restart it after you change them. See [Agents](agents.md).

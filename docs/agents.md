# Using STOCKEX from an AI agent

There are three ways in. All of them are research only: nothing here can place an order.

| Interface | Use it when |
| --- | --- |
| [MCP server](#mcp-server) | An agent should query your data and decisions |
| [Research committee](#research-committee) | You want LLM specialists to review one company's evidence |
| [Skills](#skills) | An agent should follow the full research workflow |

## MCP server

`stockex mcp` serves read-only tools over stdio. It needs no extra packages and supports protocol version `2026-07-28` and the older versions back to `2024-11-05`.

For Claude Code:

```bash
claude mcp add stockex -- stockex mcp --workspace /data/my-desk
```

That serves a [`stockex daily`](daily.md) folder. To choose each file yourself:

```bash
claude mcp add stockex -- stockex mcp --market-db /data/market.sqlite3 --scorecard /data/scorecard.json --events /data/events.csv --events-through 2026-10-31 --holdings /data/holdings.csv --cash 250000
```

`stockex_scan` returns share counts only when the server knows your account (`--cash`, and `--holdings` if you have any). `stockex_decide` also needs the account's current drawdown. A workspace supplies it; otherwise the agent should ask you. Restart the server when the event calendar or cash changes.

For clients that use a JSON file:

```json
{
  "mcpServers": {
    "stockex": {
      "command": "stockex",
      "args": ["mcp", "--market-db", "/data/market.sqlite3", "--scorecard", "/data/scorecard.json"]
    }
  }
}
```

| Tool | Returns |
| --- | --- |
| `stockex_decide` | `ENTER`, `WATCH` or `AVOID` with every gate ([details](decisions.md)) |
| `stockex_scan` | Ranked setups with risk plans |
| `stockex_market_health` | Whether a session's data is usable |
| `stockex_market_status` | Imported coverage and gaps |
| `stockex_price_history` | Adjusted daily bars for one symbol |
| `stockex_portfolio_risk` | Risk report for the configured holdings |
| `stockex_trade_costs` | Itemised charges and break-even |
| `stockex_journal_report` | Forward-test results |
| `stockex_list_setups` | Setup versions and thresholds |
| `stockex_evidence_packet` | Point-in-time facts for one security |
| `stockex_check_research` | Why a set of specialist reports passes or fails the gate |

**What an agent can and cannot do.** You choose every file when you start the server. No tool takes a path, a URL or SQL. SQLite opens the databases read-only. Tools never call Jev or another paid model, and errors do not reveal local paths. An agent can see everything in the files you pass, including holdings, and its provider then sees what it reads.

The databases must already use the current schema. If a tool reports a file it cannot read, run `stockex market-status` or `stockex integrity` once to upgrade it.

## Research committee

`stockex committee` has Claude review frozen evidence as five specialists (fundamentals, valuation, market, risk, and legal and credit). A skeptic in a separate context then challenges every finding. The result goes through the same [research gate](agent-research.md) as human reports.

```bash
pip install '.[agents]'
```

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

```bash
stockex committee evidence.json --out runs/company-001 --dry-run
```

```bash
stockex committee evidence.json --out runs/company-001
```

The input holds `evidence_packet`, or `evidence` to read the point-in-time store, in the [research format](agent-research.md) without `reports` and `skeptical_review`. `--dry-run` checks the evidence without calling a model.

A full run makes six billed API calls and sends the evidence to Anthropic, so check that your data licence allows it. The default model, Claude Opus 5.6, requires 30-day data retention; under zero data retention choose another with `--model`. `--skeptic-model` gives the skeptic a different model, which reduces shared blind spots. If a safety classifier declines a request, the API may retry it on a fallback model. The bundle records the model that answered each call.

What code enforces, whatever the model says:

- Evidence that could not pass the gate stops the run before any call.
- A finding that cites an observation not in the evidence loses all its citations, which blocks approval.
- A refusal, a truncated answer or an API failure leaves that review incomplete, which blocks approval.
- Any concern, unknown or challenged finding blocks approval.
- The model cannot set identities, digests, statuses or the final decision.

Evidence often contains text written by outsiders. The prompt marks it as data and asks reviewers to report embedded instructions, but no prompt can guarantee that a model ignores them. `PASS` means every finding was cited and accepted. It does not mean the sources or conclusions are true.

## Skills

The repository is a Claude Code plugin with thirteen specialist skills:

```text
/plugin marketplace add RealBhupesh/stokex-research-harness-for-your-agents
/plugin install stockex@stockex
```

For other agents, load [SKILL.md](../SKILL.md) and keep the repository's folders together.

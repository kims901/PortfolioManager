# Sample data: DynamoDB tables and the S3 memory bucket

What the app stores, with one sample record per table. All IDs and values are made up. Field names and formats come from `backend/shared/db.py`, `backend/shared/limits.py`, `backend/shared/memory_store.py` and `infra/data.yaml`. DynamoDB stores numbers as `Decimal`; they are shown here as plain numbers.

Every table's partition key is the Clerk user ID (`user_id`, the `sub` of the verified token), so each query only reaches one user's rows. All eight tables have encryption, point-in-time recovery and deletion protection. When a user is deleted in Clerk, the daily cleanup Lambda (`backend/cleanup/`) removes their rows and memory file.

| Table | Key | What one row is | Expires |
|---|---|---|---|
| Accounts | `user_id` | The user's one account: cash, holdings, settings, current strategy | No |
| Trades | `user_id` + `sk` (`<time>#<trade_id>`) | One buy or sell | No |
| History | `user_id` + `ts` | One portfolio value point for the chart | No |
| Strategies | `user_id` + `version` | One version of the strategy text | No |
| Runs | `user_id` + `run_id` | One agent run and its status | No |
| Logs | `user_id` + `sk` (`<time>#<random>`) | One activity line for the Run now window | After 14 days (`ttl`) |
| Traces | `user_id` + `sk` (`<run_id>#<span_id>`) | One span of a run's trace for the dashboard's Trace card | After 30 days (`ttl`) |
| Limits | `user_id` + `key` | A lock, a counter or an idempotency key | Yes (`ttl`) |

## 1. Accounts

Created on first sign-in by `Repository.ensure_account` with a conditional write, then filled in by `onboard`, `execute_trade`, `change_strategy` and `finish_run`. `version` is checked on every trade so two writers can't both change the balance.

```json
{
  "user_id": "user_2EXAMPLEabc123",
  "balance": 6412.35,
  "starting_balance": 10000,
  "holdings": {
    "MSFT": { "quantity": 5, "cost": 2187.40 },
    "NVDA": { "quantity": 8, "cost": 1400.25 }
  },
  "version": 7,
  "next_mode": "rebalance",
  "onboarded": true,
  "style": "systematic",
  "strategy": "Hold 4 to 6 large-cap tech names; trim any position above 30% of the portfolio.",
  "strategy_version": 2,
  "planner_model": "openai.gpt-oss-120b",
  "trader_model": "openai.gpt-oss-120b",
  "researcher_model": "openai.gpt-oss-120b",
  "pushover_user_key": "",
  "schedule": null,
  "latest_appraisal": "Added to MSFT after earnings; cash kept at about 64%.",
  "latest_run_id": "r-20261226T190630Z-3f9a1c2e",
  "created_at": "2026-12-20T15:02:11Z",
  "updated_at": "2026-12-26T19:09:12Z"
}
```

`style` is one of `patience`, `bold`, `systematic`, `crypto`. `next_mode` alternates between `trade` and `rebalance` after each successful run, flipping from the mode that ran. Run now can use the other mode for one run without changing it. `cost` in `holdings` is the total cost of the shares held, not the price per share.

## 2. Trades

Written by `Repository.execute_trade` in the same transaction as the account update, the idempotency key and the per-run trade count.

```json
{
  "user_id": "user_2EXAMPLEabc123",
  "sk": "2026-12-26T19:09:12Z#t-20261226T190912Z-7b2e4d10",
  "trade_id": "t-20261226T190912Z-7b2e4d10",
  "symbol": "MSFT",
  "side": "buy",
  "quantity": 2,
  "price": 437.4800,
  "total": 874.96,
  "realized_pnl": 0,
  "rationale": "Earnings beat and raised cloud guidance; fits the large-cap tech strategy.",
  "timestamp": "2026-12-26T19:09:12Z",
  "run_id": "r-20261226T190630Z-3f9a1c2e"
}
```

`price` is the execution price per share with the spread included. `realized_pnl` is only set on sells.

## 3. History

Written by `Repository.record_value`.

```json
{
  "user_id": "user_2EXAMPLEabc123",
  "ts": "2026-12-26T19:09:40Z",
  "value": 10128.62,
  "reason": "run_end"
}
```

`reason` is `start` (onboarding), `trade` (after each trade) or `run_end` (end of a run).

## 4. Strategies

Written by `Repository.onboard` (version 1) and `Repository.change_strategy` (every later version), together with the account's `strategy` and `strategy_version`.

```json
{
  "user_id": "user_2EXAMPLEabc123",
  "version": 2,
  "strategy": "Hold 4 to 6 large-cap tech names; trim any position above 30% of the portfolio.",
  "reason": "Concentration in NVDA rose too high; adding a size cap.",
  "run_id": "r-20261223T150405Z-a1b2c3d4",
  "created_at": "2026-12-23T15:07:52Z",
  "portfolio_value": 10044.10,
  "source": "trader"
}
```

`source` is `user` for the first version, `user_edit` when the user changes it, and `trader` when the Trader changes it.

## 5. Runs

Created by `run_now` in `backend/api/app.py` (or by the Planner for scheduled runs) with `put_run`, updated with `update_run`, and closed with `finish_run`. A finished run:

```json
{
  "user_id": "user_2EXAMPLEabc123",
  "run_id": "r-20261226T190630Z-3f9a1c2e",
  "created_at": "2026-12-26T19:06:30Z",
  "status": "succeeded",
  "trigger": "run_now",
  "queued_at": "2026-12-26T19:06:30Z",
  "started_at": "2026-12-26T19:06:31Z",
  "agent": "trader",
  "focus": {
    "focus": "Look into this week's large-cap tech earnings and how they affect MSFT and NVDA.",
    "symbols": ["MSFT", "NVDA"],
    "reason": "Both are held, and the strategy caps any one position at 30%."
  },
  "brief": {
    "summary": "MSFT beat estimates and raised cloud guidance. NVDA was flat after new export news. Analysts expect large-cap tech to stay strong into January.",
    "findings": [
      { "claim": "MSFT beat Q2 estimates and raised cloud guidance.", "symbols": ["MSFT"], "source_index": 0 },
      { "claim": "NVDA closed flat after the export announcement.", "symbols": ["NVDA"], "source_index": 1 }
    ],
    "sources": [
      { "title": "Example News: Microsoft beats estimates", "url": "https://news.example.com/msft-q2", "date": "2026-12-23" },
      { "title": "Example Markets: Chip stocks and export rules", "url": "https://markets.example.com/nvda-exports", "date": "2026-12-24" }
    ],
    "as_of": "2026-12-26T19:07:58Z"
  },
  "appraisal": "Added to MSFT after earnings; cash kept at about 64%.",
  "trades": 1,
  "followups": 0,
  "tokens": 48210,
  "duration_s": 192.4,
  "finished_at": "2026-12-26T19:09:43Z"
}
```

`focus` is the Planner's `ResearchFocus` (what the Researcher should look into, up to 8 symbols, and why), saved as the Researcher starts. `brief` is the Researcher's `ResearchBrief` (a 3 to 6 sentence summary, up to 12 findings, the sources and when the research was done), saved before the Trader starts. Both are in `backend/shared/models.py`.

A failed run has `status: "failed"` (or `research_failed`) with `error` and `error_type` filled in. A cancelled run has `status: "cancelled"` and `cancel_requested: true`. Other statuses are `queued`, `running` and the `skipped_*` values (most are listed in `RunStatus` in `backend/shared/models.py`).

## 6. Logs

Written by `Repository.write_log`. The Run now window reads them by run ID.

```json
{
  "user_id": "user_2EXAMPLEabc123",
  "sk": "2026-12-26T19:06:35Z#4c9e1a",
  "datetime": "2026-12-26T19:06:35Z",
  "type": "trace",
  "message": "Chose what to research",
  "run_id": "r-20261226T190630Z-3f9a1c2e",
  "agent": "planner",
  "ttl": 1799521595
}
```

Tool lines also carry `tool` (the tool's name only, never its arguments) and `phase` (`start` or `end`). DynamoDB deletes the row after `ttl`, 14 days (`LOG_TTL_DAYS`).

## 7. Traces

One span of a run's trace, for the dashboard's Trace card (`backend/shared/run_trace.py`). Steps and agents are saved when they start and get `ended_at` when they end; model and tool calls are saved whole when they end. `kind` is `run`, `lambda`, `step`, `agent`, `llm` or `tool`. A model call has `model` and `tokens`; a tool call from an MCP server has `server`. Names and times only: no prompts, tool arguments or model output. `parent_id` joins the spans of the three Lambdas into one tree.

```json
{
  "user_id": "user_2EXAMPLEabc123",
  "sk": "r-20270101T143000Z-7c1e9a2b#8f3a61d0c2b47e95",
  "run_id": "r-20270101T143000Z-7c1e9a2b",
  "span_id": "8f3a61d0c2b47e95",
  "parent_id": "span_5d2f8c1a9b3e4f6a7c8d9e0f",
  "kind": "llm",
  "name": "openai.gpt-oss-120b-1:0",
  "model": "openai.gpt-oss-120b-1:0",
  "tokens": 1842,
  "error": false,
  "started_at": "2027-01-01T14:30:21.412Z",
  "ended_at": "2027-01-01T14:30:24.087Z",
  "ttl": 1800376224
}
```

## 8. Limits

Short-lived locks and counters from `backend/shared/limits.py` and `Repository.execute_trade`. Every row expires by `ttl`. The run lock while a run is going:

```json
{
  "user_id": "user_2EXAMPLEabc123",
  "key": "lock#run",
  "owner": "r-20261226T190630Z-3f9a1c2e",
  "expires": 1798312891,
  "ttl": 1798316491
}
```

The other kinds of `key`:

| Key | What it holds |
|---|---|
| `lock#<name>` | A lock (`owner`, `expires`), for example the run lock and the memory lock |
| `rate#<name>#<window>` | Count `n` of actions in a time window, for example Run now clicks per hour |
| `api#<window>` | Count `n` of API requests in the current minute |
| `runs#<YYYY-MM-DD>` | Count `n` of agent runs that day (UTC) |
| `trades#<run_id>` | Count `n` of trades in one run |
| `idem#<hash>` | The `trade_id` already saved for that trade, so a retry can't save it twice |

A counter row looks like `{ "user_id": "...", "key": "runs#2026-12-26", "n": 3, "ttl": 1798484400 }`.

## S3 memory bucket

No rows here: one object per user, the Researcher's knowledge graph as a SQLite file.

```text
s3://<memory-bucket>/memory/user_2EXAMPLEabc123/memory.db
```

For each research call, `backend/shared/memory_store.py` takes the user's memory lock, downloads the file to a new `/tmp` folder, runs the memory MCP server against it, and uploads it back with a conditional write. The Researcher only sees it through the memory tools, as entities with observations (for example, MSFT with "Beat Q2 estimates on Dec 23"). Versioning is on; old versions are removed after 30 days, keeping the 10 newest.

The two other buckets hold no user data: the site bucket with the built frontend (`infra/frontend.yaml`) and the artifact bucket for CloudFormation templates (`infra/foundation.yaml`).

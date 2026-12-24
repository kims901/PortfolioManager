# Architecture

```mermaid
flowchart LR
  subgraph Browser
    SPA[React app<br/>Clerk React SDK]
  end
  subgraph Edge["CloudFront (+ optional WAF rate limit)"]
    CF[Distribution]
    FN[CloudFront Function<br/>React routes -> index.html]
  end
  S3site[(S3 site bucket<br/>private, OAC)]
  APIGW[API Gateway HTTP API<br/>JWT authorizer: Clerk]
  subgraph Lambdas
    API[api<br/>FastAPI + Mangum]
    PL[planner]
    RS[researcher]
    TR[trader]
    CL[cleanup<br/>daily]
  end
  SCH[EventBridge Scheduler<br/>one schedule per user]
  DLQ[(SQS dead-letter queue)]
  DDB[(DynamoDB<br/>accounts, trades, history,<br/>strategies, runs, logs, limits)]
  MEM[(S3 memory bucket<br/>memory/user_id/memory.db)]
  SM[(Parameter Store<br/>API keys, SecureString)]
  CLERK[Clerk]
  EXT[OpenAI and other models<br/>Tavily, Massive, Pushover]

  SPA -->|HTTPS| CF
  CF -->|/*| FN --> S3site
  CF -->|/api/* no cache| APIGW --> API
  SPA <-->|sign-in| CLERK
  API -->|Run now, async| PL
  API -->|create/update/delete| SCH
  SCH -->|user_id + trigger| PL
  SCH -.failed delivery.-> DLQ
  PL -->|sync| RS
  PL -->|sync, with brief| TR
  TR -->|follow-up research, max 2| RS
  API & PL & RS & TR & CL --> DDB
  RS --> MEM
  CL -->|is the user gone?| CLERK
  PL & RS & TR & API & CL --> SM
  RS & TR & PL --> EXT
```

## One run

1. The user's schedule (or **Run now**) invokes the **Planner** with only `user_id` and a trigger.
2. Plain code checks, in order: the user picked a style; the market is open (NYSE calendar with
   holidays and early closes; always open in simulator mode; any failure means closed) unless
   `RUN_EVEN_WHEN_MARKET_IS_CLOSED`; the per-user lock (no overlapping runs); the daily run cap.
   It reads the next mode (`trade` or `rebalance`) from DynamoDB.
3. Code calculates the performance facts: realized and unrealized profit per position, win rate,
   total return, return since the last strategy change, and recent trade rationales.
4. One small LLM call (`gpt-5.4-mini`) picks the research focus (`ResearchFocus`).
5. The Planner invokes the **Researcher** Lambda, which locks the user's memory, downloads it to a
   fresh `/tmp` folder, runs Fetch, Tavily and Memory MCP servers, returns a `ResearchBrief`
   with sources and dates, checkpoints and uploads the database with a conditional write, and
   deletes the local copy. **If this first research fails, the run stops and nothing is traded.**
6. The Planner invokes the **Trader** Lambda with the brief. The Trader has the Accounts, Push and
   Market Data MCP servers and a `Researcher` tool (at most two follow-ups, never overlapping).
   It trades or holds, may change its strategy with a reason, sends a push summary, and ends with
   a 2 to 3 sentence appraisal.
7. The Planner saves the portfolio value, the appraisal and the final status, and flips the mode
   only after a successful run. The lock is always released.

Timeouts: Planner Lambda 900 s; Researcher 240 s (agent 170 s); Trader 560 s (agent up to 480 s
including follow-ups). Each model call has a 90 s limit and no automatic retries. The Planner
keeps a safety margin so it can always save a final status.

## Agents and their context

| Agent | Model | Sees | Tools |
|---|---|---|---|
| Planner (focus only) | gpt-5.4-mini | strategy, performance facts, mode | none |
| Researcher | the user's model | the research request | Fetch (safe), Tavily `tavily_search`, Memory (libSQL knowledge graph) |
| Trader | the user's model | strategy, performance facts, brief | Accounts, Push, Market Data (Massive's server or the simulator), Researcher (max 2) |

Agents exchange `ResearchFocus`, `ResearchBrief`, `TraderRequest` and `TraderResponse`
Pydantic objects (`backend/shared/models.py`), never conversations.

## Data model (DynamoDB, partition key `user_id` everywhere)

| Table | Sort key | Contents |
|---|---|---|
| accounts | none | cash (Decimal), holdings `{symbol: {quantity, cost}}`, version, next mode, style, strategy, model, Pushover user key, schedule settings |
| trades | `timestamp#trade_id` | side, quantity, execution price, total, realized profit, rationale, run ID |
| history | `ts` | portfolio value points (after each trade and at the end of each run) |
| strategies | `version` | every strategy with date, run ID, reason and portfolio value at the change |
| runs | `run_id` | status, mode, trigger, focus, research brief, appraisal, error, token use, duration |
| logs | `ts#random` | activity log from trace metadata; expires after 14 days (TTL) |
| limits | `key` | run and memory locks, rate-limit counters, daily run counts, trade idempotency keys (TTL) |

Trades update the account in a DynamoDB transaction that checks a version number, claims an
idempotency key and counts against a per-run trade limit, so simultaneous or repeated trades are
never lost or doubled.

## Security

- Clerk session tokens from a JWT template with `aud = portfolio-manager-api`. API Gateway checks
  issuer, audience and expiry; the API Lambda checks them again plus the authorized party
  (`azp`) and takes the user ID only from `sub`.
- Least-privilege IAM role per Lambda. API keys are read from Parameter Store (SecureString) at
  cold start; only the parameter path and names are in environment variables.
- Untrusted content (web pages, search results, memory, briefs, strategy text) is labelled as data
  in every prompt and can never change rules, tools or limits; the user ID is never chosen by an
  LLM.
- The Fetch server refuses private, loopback, link-local, multicast and cloud-metadata addresses,
  checks again at connect time and after every redirect, and stops reading after 2 MB.
- Rate limits: API Gateway throttling (stricter for Run now and schedule changes), optional WAF
  per-IP rule, and per-user limits in DynamoDB (Run now per hour, schedule changes, resets, a
  daily cap on agent runs).

## Stacks

| Stack | Template | Contents |
|---|---|---|
| `portfolio-manager-foundation` | `infra/foundation.yaml` | ECR repositories, artifact bucket, CloudFormation execution role, GitHub OIDC provider and deploy role |
| `portfolio-manager-data` | `infra/data.yaml` | tables (retained, PITR, deletion protection), memory bucket (retained, versioned, encrypted) |
| `portfolio-manager-backend` | `infra/backend.yaml` | five Lambdas, roles, HTTP API and JWT authorizer, schedule group, DLQ, alarms, optional budget |
| `portfolio-manager-frontend` | `infra/frontend.yaml` | site bucket, Origin Access Control, CloudFront and its routing function, optional WAF, CloudFront's free flat-rate plan and custom domain |

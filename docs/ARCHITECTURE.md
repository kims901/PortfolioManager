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
  BR[Amazon Bedrock<br/>Nova, OpenAI GPT, DeepSeek]
  EXT[Tavily, Massive, Pushover]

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
  TR -->|follow-up research, max 1| RS
  API & PL & RS & TR & CL --> DDB
  RS --> MEM
  CL -->|is the user gone?| CLERK
  PL -->|is the user premium?| CLERK
  PL & RS & TR & API & CL --> SM
  RS & TR & PL --> BR
  RS & TR & PL --> EXT
```

## One run

1. The user's schedule (or **Run now**) invokes the **Planner** with only `user_id` and a trigger
   (Run now also sends the mode the user left picked or switched to in the Start run window).
2. Plain code checks, in order: the user picked a style; the market is open (NYSE calendar with
   holidays and early closes; always open in simulator mode; any failure means closed) unless
   `RUN_EVEN_WHEN_MARKET_IS_CLOSED`; the per-user lock (no overlapping runs); the daily run cap.
   It takes the mode Run now sent, or otherwise (always for scheduled runs) reads the next mode
   (`trade` or `rebalance`) from DynamoDB, asks Clerk once whether the
   user is premium, and picks the Planner, Researcher and Trader models: the schedule's own
   models for a scheduled run, the Settings models for Run now, each falling back to gpt-oss-120b
   if the user may not use it.
3. Code calculates the performance facts: realized and unrealized profit per position, win rate,
   total return, return since the last strategy change, and recent trade rationales.
4. One small LLM call with the user's Planner model (OpenAI gpt-oss-120b on Bedrock unless they
   picked another) picks the research focus (`ResearchFocus`).
5. The Planner invokes the **Researcher** Lambda, which locks the user's memory, downloads it to a
   fresh `/tmp` folder, runs Fetch, Tavily and Memory MCP servers, returns a `ResearchBrief`
   with sources and dates, checkpoints and uploads the database with a conditional write, and
   deletes the local copy. **If this first research fails, the run stops and nothing is traded.**
6. The Planner invokes the **Trader** Lambda with the brief. The Trader has the Accounts, Push and
   Market Data MCP servers and a `Researcher` tool (at most one follow-up, never overlapping).
   It trades or holds, may change its strategy with a reason, sends a push summary, and ends with
   a 2 to 3 sentence appraisal.
7. The Planner saves the portfolio value, the appraisal and the final status, and flips the mode
   only after a successful run, from the mode that ran. A mode picked in Run now is never saved as
   the next mode. The lock is always released.

Timeouts: Planner Lambda 900 s; Researcher 240 s (agent 170 s); Trader 560 s (agent up to 480 s
including follow-ups). Each model call has a 90 s limit and no automatic retries. The Planner
keeps a safety margin so it can always save a final status.

## Agents and their context

| Agent | Model | Sees | Tools |
|---|---|---|---|
| Planner (focus only) | the user's planner model (gpt-oss-120b by default) | strategy, performance facts, mode | none |
| Researcher | the user's researcher model | the research request | Fetch (safe), Tavily `tavily_search`, Memory (libSQL knowledge graph) |
| Trader | the user's trader model | strategy, performance facts, brief | Accounts, Push, Market Data (Massive's server or the simulator), Researcher (max 1) |

Agents exchange `ResearchFocus`, `ResearchBrief`, `TraderRequest` and `TraderResponse`
Pydantic objects (`backend/shared/models.py`), never conversations.

All models run on Amazon Bedrock (Converse API, `backend/shared/bedrock.py`), called with each
agent Lambda's IAM role. Users pick a planner, a trader and a researcher model for Run now in
Settings, and another set for scheduled runs on the Schedule page. Premium users (`{"premium": true}` in their
Clerk public metadata) may pick any model; everyone else can't pick Amazon Nova Pro or OpenAI
GPT-5.5, and their scheduled runs use only gpt-oss-20b, GPT-6 Luna, gpt-oss-120b or GPT-5.6 Luna.
The API refuses other choices with 403, and the Planner checks again at run time.

## Data model (DynamoDB, partition key `user_id` everywhere)

| Table | Sort key | Contents |
|---|---|---|
| accounts | none | cash (Decimal), holdings `{symbol: {quantity, cost}}`, version, next mode, style, strategy, trader and researcher models, Pushover user key, schedule settings (with their own models) |
| trades | `timestamp#trade_id` | side, quantity, execution price, total, realized profit, rationale, run ID |
| history | `ts` | portfolio value points (after each trade and at the end of each run) |
| strategies | `version` | every strategy with date, run ID, reason and portfolio value at the change |
| runs | `run_id` | status, mode, trigger, focus, research brief, appraisal, error, token use, duration |
| logs | `ts#random` | activity log from trace metadata; expires after 14 days (TTL) |
| limits | `key` | run and memory locks, rate-limit counters, daily run counts, trade idempotency keys (TTL) |

Trades update the account in a DynamoDB transaction that checks a version number, claims an
idempotency key and counts against a per-run trade limit, so simultaneous or repeated trades are
never lost or doubled.

## Live dashboard refresh

An open dashboard re-prices the holdings every `DASHBOARD_REFRESH_SECONDS` (30 by default, 10 to
300) while the market is open, by calling `GET /api/portfolio` again. No agent and no model is
involved: the API values the holdings with `PriceService` (Massive's REST API, or the simulator)
and plain arithmetic. The browser reads the interval from the response (`refresh_seconds`).

- It polls only while the tab is visible and no run is active; while the market is closed it
  polls every 5 minutes, enough to notice the open and runs that start.
- The API caches each symbol's price for the same number of seconds, per Lambda container, and
  only one request at a time fetches a symbol, so open tabs and users holding the same stock share
  a Massive call. Separate containers keep separate caches. Agents keep their 20-second cache.
- Nothing is written on a refresh. The history table still gains a point only after a trade and
  at the end of a run. The chart draws the refreshed values as a dashed line after the last saved
  point; they live in the tab only and are gone after a reload.
- At the 10-second minimum one tab sends 6 portfolio calls and 2 trades calls a minute, far under
  `API_REQUESTS_PER_MINUTE` (25).

## Security

- Clerk session tokens from a JWT template with `aud = portfolio-manager-api`. API Gateway checks
  issuer, audience and expiry; the API Lambda checks them again plus the authorized party
  (`azp`) and takes the user ID only from `sub`. Premium status comes from the token's `premium`
  claim, which only the Clerk dashboard or the secret key can set, never the user.
- Least-privilege IAM role per Lambda. API keys are read from Parameter Store (SecureString) at
  cold start; only the parameter path and names are in environment variables. Model calls use
  `bedrock:InvokeModel` on the app's models only; no role can subscribe to Marketplace models.
- Untrusted content (web pages, search results, memory, briefs, strategy text) is labelled as data
  in every prompt and can never change rules, tools or limits; the user ID is never chosen by an
  LLM.
- The Fetch server refuses private, loopback, link-local, multicast and cloud-metadata addresses,
  checks again at connect time and after every redirect, and stops reading after 2 MB.
- Rate limits, in three layers:
  1. AWS WAF on CloudFront (optional, on by default): requests per IP address in any 5 minutes.
  2. API Gateway throttling for the whole API (25 a second, burst 50), tighter for Run now and
     schedule changes, and 5 a second for the public health check.
  3. Per-user limits in the API, stored in the DynamoDB limits table: every signed-in request
     counts against `API_REQUESTS_PER_MINUTE` (25 by default; one tab watching a run with the Run
     now window open sends about 11 polls a minute plus a few one-off refreshes, and an idle
     dashboard 4 at the default 30-second refresh, see `src/hooks.ts`), plus Run now per hour, schedule and settings changes,
     resets and the daily cap on agent runs. A limit answers 429 with `Retry-After`.
  The first two protect the service as a whole; the third stops one user, or one leaked token,
  from using up the shared budget for everyone else.

## Logging and tracing

Every log line is one JSON object (`backend/shared/observability.py`), so CloudWatch Logs
Insights can filter on any field. Secrets and tokens are redacted, users appear only as a
short hash (`user`), and prompts and model output are never logged.

- **One ID per run.** The run ID is the trace ID. The API, Planner, Researcher and Trader add it
  to every line they write during a run, so one query shows the whole run across four Lambdas:
  `fields time, component, message, duration_ms, outcome, error_type | filter run_id = "r-..." | sort time`.
- **Spans.** Each step (`run`, `choose focus`, `agent call`, `research`, `trade`,
  `follow-up research`) logs a `started` and a `finished` or `failed` line with its own
  `span_id`, its caller's `parent_span_id`, `duration_ms` and `outcome`. The caller's span ID
  travels inside the Lambda payload, so the researcher's lines point back to the planner or
  trader step that asked for the research.
- **Agent internals.** A trace processor writes one line per finished agent turn, model call
  (with tokens), tool call and MCP tool listing, with its duration and any error. The same
  events still go to the user's activity log, and, when an `OPENAI_API_KEY` is set, to the
  OpenAI Traces page, where all traces of one run share the run ID as their group.
- **API requests.** Each request gets API Gateway's request ID (returned as `X-Request-ID`) and
  one access line with route, status, duration and user hash. An unexpected error is logged with
  its traceback and answered with a plain 500 that names the request ID.
- **Errors.** Agent calls fail with a kind (`timeout`, `throttled`, `unreachable`,
  `function_error`, ...) and agent runs with an `error_type` (`timeout`, `max_turns`,
  `model_rate_limited`, `tool_server_error`, ...). The run record stores `error_type` and an
  error message that names the step (`research`, `trade`, ...). A Lambda invoke that AWS
  refused before it started is tried once more; nothing else is retried.
- **Metrics** (Embedded Metric Format, namespace `PortfolioManager`): `FailedRuns`,
  `AgentCallErrors` (per target Lambda), `RateLimited` and `ApiErrors`.

## Stacks

| Stack | Template | Contents |
|---|---|---|
| `portfolio-manager-foundation` | `infra/foundation.yaml` | ECR repositories, artifact bucket, CloudFormation execution role, GitHub OIDC provider and deploy role |
| `portfolio-manager-data` | `infra/data.yaml` | tables (retained, PITR, deletion protection), memory bucket (retained, versioned, encrypted) |
| `portfolio-manager-backend` | `infra/backend.yaml` | five Lambdas, roles, HTTP API and JWT authorizer, schedule group, DLQ, alarms, optional budget |
| `portfolio-manager-frontend` | `infra/frontend.yaml` | site bucket, Origin Access Control, CloudFront and its routing function, optional WAF, CloudFront's free flat-rate plan and custom domain |

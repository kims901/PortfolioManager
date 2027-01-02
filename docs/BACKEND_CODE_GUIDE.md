# Backend code guide

Written Dec 23, 2026, and updated Dec 24, 2026, for `main` after PR #11 (Bedrock models, the nine-model list, premium users and GPT-6 Luna as the default). The [AWS infrastructure and deploy guide](AWS_DEPLOY_GUIDE.md) and the [Docker guide](DOCKER_GUIDE.md) cover the templates and images.

## How to read this guide

The backend is about 7,500 lines of Python 3.13 (about 5,800 without the tests) in `backend/`, split into five Lambda functions that share one library. The API Lambda (FastAPI) answers every `/api` call from the frontend and never calls a model. A run is three more Lambdas built from one Docker image: the planner decides whether to run and what to research, the researcher reads the web and its memory, and the trader buys or sells through tools. Every model call goes to Amazon Bedrock through the Lambdas' IAM roles, so no model API key is stored anywhere. A fifth Lambda cleans up deleted users once a day. Data lives in seven DynamoDB tables and one S3 bucket, keys live in Parameter Store, and each user’s schedule is an EventBridge Scheduler entry.

This guide covers `main` file by file in reading order. The [Frontend code guide](FRONTEND_CODE_GUIDE.md) covers `frontend/`, and the [AWS infrastructure and deploy guide](AWS_DEPLOY_GUIDE.md) covers the templates, scripts and workflows.

```mermaid
flowchart TD
  API["API Lambda (FastAPI)<br/>Run now: POST /api/runs"] -- "async invoke" --> P
  SCH["EventBridge Scheduler<br/>one schedule per user"] -- "user_id and trigger only" --> P
  P["planner.py<br/>checks market hours, run lock, daily cap, premium<br/>one small model call picks the research focus"]
  P -- "initial research" --> R["researcher.py<br/>returns a ResearchBrief with sources<br/>MCP: fetch, tavily_search, memory"]
  P -- "brief, then trade" --> T["trader.py<br/>trades or holds, writes the appraisal<br/>MCP: accounts, market data, push"]
  T -- "at most 1 follow-up" --> R
  R --> S3[("S3 memory bucket<br/>one SQLite file per user")]
  T --> DDB[("DynamoDB, 8 tables<br/>each trade is one guarded transaction")]
```

The API only starts a run; the planner owns it from there and always records a final status. The trader is the only part that can change an account, and it does so through the accounts MCP server, which uses code-set user IDs and DynamoDB transactions.

### The five files worth reading first

1. `backend/api/app.py`: every endpoint the frontend calls.
2. `backend/agents/planner.py`: how a run starts, what it checks, and how it ends.
3. `backend/shared/db.py`: the tables and the trade transaction.
4. `backend/agents/trader.py` with `backend/agents/templates.py`: the trading agent and its rules.
5. `backend/shared/config.py`: every setting and limit in one place.

### Folder map

| Path | What lives there |
| --- | --- |
| `backend/api/` | FastAPI app, its dependencies, and the Lambda handler |
| `backend/agents/` | Planner, researcher and trader Lambdas, prompts, MCP launch settings, the local mocked cycle |
| `backend/mcp_servers/` | Accounts, market (simulator), push and safe-fetch MCP servers; pinned Node servers in `node/` |
| `backend/shared/` | Config, keys, auth, premium users, Bedrock model adapter, DynamoDB repository, money, prices, market hours, limits, schedules, memory, logging |
| `backend/cleanup/` | Daily job that removes data for users deleted in Clerk |
| `backend/tests/` | pytest suite with every outside service mocked |
| `backend/local_server.py` | Runs the whole backend on your machine |
| `docker/` | The two Lambda images: API (also cleanup) and agents |
| `pyproject.toml`, `uv.lock`, `.env.example`, `config/settings.json` | Dependencies and settings |

## 1. Project setup and configuration

**`pyproject.toml`** (repo root): one Python project for the whole backend, Python 3.13 only, managed with `uv` (`uv.lock` pins every version; it’s generated, don’t edit it). Runtime libraries: `openai-agents` (the OpenAI Agents SDK that runs the planner’s focus call, the researcher and the trader; its model calls go to Bedrock through `shared/bedrock.py`, not to OpenAI), `mcp` (to write and talk to MCP tool servers), `fastapi` and `mangum` (the API and its Lambda adapter), `boto3` (AWS, including the Bedrock Runtime client), `pydantic` (every object passed between parts), `pyjwt[crypto]` (verifying Clerk tokens), `httpx` (outbound HTTP), `exchange-calendars` (NYSE trading days and holidays), `massive` (the live market-data client), `markdownify` (turning fetched web pages into text) and `certifi`. The dev group adds pytest, `moto` (fake AWS for tests), ruff, mypy, pip-audit, cfn-lint, actionlint and uvicorn. `[tool.uv] package = false` means the code runs as modules from the repo root (`python -m backend.local_server`), not as an installed package. The ruff rules include `S` (security checks), and pytest runs async tests automatically.

**`.env.example`**: copy to `.env` at the repo root for local runs (never commit `.env`). It has three groups: app settings (`RUN_EVERY_N_MINUTES`, `RUN_EVEN_WHEN_MARKET_IS_CLOSED`, `RUN_NOW_WHEN_MARKET_IS_CLOSED`, `USE_MANY_MODELS`, `DAILY_RUN_CAP`), Clerk keys for a development instance plus `CLERK_AUDIENCE`, and API keys. `TAVILY_API_KEY` is needed for real agent runs, `BEDROCK_AWS_PROFILE` names the AWS profile that signs Bedrock model calls locally (default `default`), and `BEDROCK_REGION` is where they go (default `us-east-1`). `MASSIVE_API_KEY` switches prices from the simulator to live data, `PUSHOVER_TOKEN` turns on push notifications, and `OPENAI_API_KEY` only sends traces to the OpenAI Traces page.

**`config/settings.json`**: the non-secret settings for AWS. The deploy workflow passes each value to CloudFormation as a parameter, and the templates hand them to the Lambdas as environment variables. Besides the four app settings it sets the region (`us-east-1`), `STACK_PREFIX` (keep it `portfolio-manager`, because the deploy role’s permissions are scoped to that name), the Clerk JWT template and audience, WAF on or off and its rate limit, agent concurrency, log retention, an alarm email, a monthly budget, and an optional custom domain. The AWS guide will cover these in detail.

**`backend/shared/config.py`**: reads those environment variables once (`get_settings()` is cached) into a frozen `Settings` object: the app settings, every DynamoDB table name, the memory S3 bucket, the Bedrock Region and local AWS profile, the Parameter Store path and key names, Clerk issuer, audience and allowed origins, the EventBridge schedule group, role and dead-letter queue, and the names of the three agent Lambdas. Locally, `load_dotenv_if_local()` reads `.env` first, and it never runs inside Lambda. The file also holds the app’s fixed limits as constants, which is the first place to look when you want to change behavior:

| Constant | Value | What it controls |
| --- | --- | --- |
| `MODEL_OPTIONS` | 9 models | Each model's app ID, label, provider (Amazon, OpenAI, DeepSeek), Bedrock ID and output token limit |
| `DEFAULT_MODEL`, `PLANNER_MODEL` | `openai.gpt-oss-120b` | The model for new users and when only one is allowed, and the planner’s model when the user hasn’t picked one (OpenAI gpt-oss-120b on Bedrock, which needs no Marketplace subscription) |
| `SELECTABLE_MODELS` | 9 models | What users can pick when `USE_MANY_MODELS` is on |
| `PREMIUM_ONLY_MODELS` | Amazon Nova Pro, OpenAI GPT-5.5 | Only premium users may pick these, for Run now or a schedule |
| `SCHEDULE_NEEDS_PREMIUM` | "Only Premium clients can set the schedule." | The API's 403 and the Planner's skip reason when a standard user has a schedule |
| `MIN_STARTING_CASH`, `MAX_STARTING_CASH` | 1000, 1000000 | The whole-dollar starting amounts a user may choose with their starting style |
| `INITIAL_BALANCE` | 25000 | Default starting simulated cash for new and reset accounts, stored on the account as `starting_balance`. Accounts made before that field have none and count from `LEGACY_INITIAL_BALANCE` (10000) until they reset |
| `SPREAD` | 0.002 | 0.2% price spread applied to every simulated trade |
| `MAX_TURNS` | 20 | Agent turns per run (fewer turns, fewer tokens; a run that needs more fails with `max_turns`) |
| `TRADER_MAX_TURNS` | 30 | The Trader's turn limit. It makes one tool call per turn, so it needs more than the Researcher. If it reaches the limit after at least one trade, the run counts as done (its appraisal says it stopped at the limit); with no trade, it fails with `max_turns` |
| `MAX_FOLLOWUP_RESEARCH` | 1 | Extra research calls the trader can make per run |
| `MAX_TRADES_PER_RUN` | 10 | Trades per run |
| `MIN_SCHEDULE_MINUTES` | 15 | Shortest schedule interval |
| Timeouts | 45 s to 560 s | Planner focus call, researcher and trader agents and Lambdas, each model call and MCP session, sized to fit Lambda’s 15-minute limit |

`allowed_models(settings, premium=, scheduled=)` lists what a user may pick: everything when premium, everything but the premium-only models for a standard user’s Run now, and only the four schedule models for a standard user’s schedule. `user_models()` returns the trader and researcher model for a run: the Settings choices for Run now, the schedule’s own choices for a scheduled run, each falling back to the default (gpt-oss-120b) if it’s no longer allowed, for example after a user stops being premium. `user_planner_model()` does the same for the planner’s model (`planner_model`), falling back to `PLANNER_MODEL`; the older single `model` field doesn’t apply to it.

**`backend/mcp_servers/node/package.json`**: pins two Node MCP servers that get packaged into the agents’ Docker image: `tavily-mcp` (web search) and `mcp-memory-libsql` (the researcher’s memory). They are installed at build time and never fetched with `npx` at run time, and the MCP SDK is overridden to a patched version.

## 2. The API (`backend/api/`)

**`backend/api/handler.py`**: the API Lambda’s entry point, nine lines. It sets up JSON logging and wraps the FastAPI `app` in `Mangum`, which turns API Gateway HTTP API events into ASGI requests and back. `lifespan="off"` because a Lambda has no startup or shutdown phase to run.

**`backend/api/deps.py`**: FastAPI dependencies, each a small function that a route asks for with `Depends(...)`. The repository and token verifier are cached per Lambda container (`lru_cache`), so DynamoDB clients and Clerk’s signing keys are reused across requests. Tests swap any of these out with `app.dependency_overrides`. The most important one is `current_user`: it reads the `Authorization: Bearer` header, verifies the token through `TokenVerifier` (in `shared/auth.py`), counts the request against the user’s per-minute limit (`API_REQUESTS_PER_MINUTE`, 25 by default), and returns a `Principal` whose `user_id` is the Clerk user ID and whose `premium` comes from the token’s `premium` claim. Any token failure is a plain 401 “Sign in required”, with the reason in the log. Every other route takes the user from here, never from the URL or body, so one user can never ask for another user’s data.

**`backend/api/app.py`**: every endpoint, about 450 lines. It turns off the OpenAPI docs pages, and one middleware (`observe`) gives each request an ID (API Gateway’s, returned as `X-Request-ID`), writes one access log line with route, status and duration, turns any unexpected error into a logged traceback and a plain 500 that names the request ID, and adds `Cache-Control: no-store` and `nosniff`. Two exceptions become clean errors: `LimitExceeded` becomes 429 with a `Retry-After` header (and a `RateLimited` metric), and `AccountMissing` becomes 404. Money is stored as `Decimal` and only turned into JSON numbers at the edge (`_num`).

| Endpoint | What it does |
| --- | --- |
| `GET /api/health` | Returns ok; the only route with no sign-in |
| `POST /api/me` | Creates the user’s one account on first call (a conditional write, so two tabs can’t create two), returns `onboarded` and `style` |
| `GET /api/styles` | The four starting styles |
| `POST /api/onboarding` | Saves the chosen style, its starting strategy and the starting cash (`starting_cash`, whole dollars from $1,000 to $1,000,000, default $25,000; 422 outside that) once (409 if already chosen), and records the first chart point at that amount. The account's cash and `starting_balance` are set in the same transaction, which also checks the account holds nothing yet. To pick another amount later, the user resets the account |
| `GET /api/market` | Price source and whether the market is open |
| `GET /api/portfolio` | Values the holdings at current prices and returns cash, value, P/L, return %, holdings, value history, strategy, appraisal, next mode, market (source, open or closed, and `run_now_when_closed`) and any active run |
| `GET /api/trades`, `/api/activity`, `/api/strategy` | Recent trades with rationale, the run log (with a color per event type) plus the active run, and the strategy with its version history |
| `DELETE /api/activity` | “Clear activity”: deletes the user's activity log only. Trades, holdings, value history, strategies and run history stay. 409 while a run is going, so its live feed isn't cut |
| `POST /api/runs` | “Run now”: checks onboarding, the run lock, that the market is open (only with live prices and `RUN_NOW_WHEN_MARKET_IS_CLOSED` off; 409 with the next open time otherwise), the hourly limit (6 an hour) and the daily cap, saves a `queued` run, starts the planner Lambda without waiting, and returns 202 with the run ID. With `RUN_NOW_WHEN_MARKET_IS_CLOSED` on (the default) it starts whether or not the market is open; with live prices and the market closed, the Trader is told so and trades at the latest price Massive has (usually the last close). An optional JSON body `{"mode": "trade" | "rebalance"}` sets the mode for this run only (422 for any other value); without it the run uses the account's next mode. The pick is passed to the Planner and never saved. A queued or running run with no progress for 20 minutes counts as dead: it no longer blocks Run now, which marks it `failed` (`error_type` `stale`). While a run works, the Planner keeps its `agent` field (`planner`, `researcher`, `trader`) on the agent working now, or the one that failed |
| `GET /api/runs`, `/api/runs/{id}` | Run history and one run, including the research brief and appraisal |
| `GET /api/runs/{id}/events` | What each agent of one run has done so far, oldest first, for the Run now window: activity lines tagged with `agent` (`planner`, `researcher`, `trader`), plus `tool` and `phase` (start or end) for tool calls. Tool arguments are never logged |
| `GET /api/runs/{id}/trace` | The run's trace for the dashboard's Trace card: its spans (run, agent Lambda calls, steps, agents, model calls with model and tokens, tool calls with name and MCP server) in tree order, each with `depth`, `start_ms` from the start of the trace and `duration_ms` (null while still going), plus counts of agents, Lambda calls, model calls and tool calls, total tokens and failed spans. When the run is over, a span that never ended counts as failed. 404 for another user's run. Names and timings only |
| `POST /api/runs/{id}/cancel` | Cancels a queued or running run: marks it `cancelled` (with `cancel_requested`), frees the run lock so Run now works again at once, and writes an Activity line. 409 if the run has already finished. The agents stop at their next model or tool call (see `agents/cancel.py`) |
| `GET`, `PUT`, `DELETE /api/schedule` | Read, save or remove the user’s schedule, including its own trader and researcher models; a save creates or updates the EventBridge schedule and stores the config on the account. `GET` lists every model with `allowed` and `premium_only` for scheduled runs, plus `is_premium` |
| `GET`, `PUT /api/settings` | The Run now model choices and the Pushover key (letters and digits, at most 64). `GET` lists every model with `allowed` and `premium_only`, plus `is_premium` |
| `POST /api/account/reset` | Needs `{"confirm": "RESET"}`, at most 5 a day, and no run in progress; clears the account and the research memory |
| `DELETE /api/account` | Needs `{"confirm": "DELETE"}`; deletes the schedule, all data, the memory, and the user in Clerk (502 if only the Clerk step fails) |

Model choices are checked in `_check_model`: an unknown model, or any choice while `USE_MANY_MODELS` is off, is a 400; a premium-only model for a standard user is a 403 “That model is for premium users only”; and a standard user’s schedule with a model outside the four schedule models is a 403. The dropdowns already disable these, so the checks only matter for a hand-made request.

The API itself never calls a language model. The one slow action, a run, is handed to the planner Lambda with an asynchronous invoke, and the frontend then polls `/api/activity` and `/api/runs` to follow it. To add an endpoint, add a function here that takes `user: Principal = Depends(current_user)`, add its response type to `frontend/src/api.ts`, and add a test in `test_api.py`.

## 3. The shared library (`backend/shared/`)

Everything the API, the agents and the MCP servers have in common. None of it knows about HTTP or models, so it’s the easiest part to test. `config.py` is covered in section 1.

### Data and money

**`backend/shared/db.py`**: `Repository`, the only code that touches DynamoDB, about 550 lines. Every method takes the verified user ID and works only inside that user’s partition; the one exception is `all_user_ids`, used by the cleanup job. Seven tables, all keyed by `user_id`:

| Table | Sort key | Holds |
| --- | --- | --- |
| accounts | (none) | One item per user: cash `balance`, `holdings` map, `version`, style, strategy and its version, next mode, latest appraisal, schedule (with its own model choices), Run now model choices, Pushover key |
| trades | `sk` (time#trade id) | Every trade with price, total, realized P/L and rationale |
| history | `ts` | Portfolio value points for the chart |
| strategies | `version` (number) | Every strategy version with its reason |
| runs | `run_id` | Each run’s status, mode, focus, brief, appraisal, counts, tokens, duration |
| logs | `sk` | Activity log rows, deleted after 14 days by TTL |
| limits | `key` | Locks, rate-limit counters, daily run counts, per-run trade counts, trade idempotency keys, all with TTLs |

The most important method is `execute_trade`. It applies the 0.2% spread, checks cash or shares, and then writes one DynamoDB transaction with four parts: update the account only if `version` is unchanged, claim an idempotency key (built from run, side, symbol, quantity and rationale) so a retried tool call can’t trade twice, count the trade against the 10-per-run limit, and store the trade. If another write changed the account first, it re-reads and tries again, up to 5 times. Selling computes realized P/L against the average cost. `ensure_account` creates the account with a conditional write, so it happens exactly once. `onboard` and `change_strategy` are transactions too, guarded so a style is picked once and strategy versions never collide. `reset_account` deletes the user’s trades, history, strategies, runs, logs and run traces and puts the account back to `INITIAL_BALANCE` ($25,000); `delete_user` also clears the limits table and removes the account.

**`backend/shared/models.py`**: the Pydantic models passed between parts: `Position`, `Trade`, `TradeResult` and `StrategyChangeResult` (what the accounts tools return), `ResearchFocus`, `Source`, `Finding` and `ResearchBrief`, the request and response objects for each Lambda (`PlannerEvent`, `ResearchRequest`/`ResearchResponse`, `TraderRequest`/`TraderResponse`), and the `PerformanceFacts` the trader learns from. The `Field` descriptions double as instructions to the model for structured output.

**`backend/shared/money.py`**: every amount is a `Decimal`: cash and totals rounded to cents, per-share prices to four places, both with banker’s rounding, and floats converted through their text form. Timestamps are UTC ISO-8601 strings ending in `Z`, which sort correctly as text (that’s why they work as DynamoDB sort keys).

**`backend/shared/symbols.py`**: `normalize_symbol` upper-cases and trims a ticker, turns `BRK-B` or `BRK/B` into `BRK.B`, and rejects anything that isn’t a plausible US ticker.

**`backend/shared/portfolio.py`**: read-only valuation. `value_holdings` prices each position and reports any symbol with no price instead of guessing one. `performance_facts` and `facts_text` build the plain-number summary the planner and trader see: value, return, cash, each position’s unrealized and realized P/L, sell win rate, recent rationales and strategy history. Nothing here writes; chart points are saved explicitly after trades and at the end of each run.

### Prices and market hours

**`backend/shared/market_data.py`**: `PriceService` picks one source per process: Massive when `MASSIVE_API_KEY` is set, the simulator otherwise, never mixed. With Massive it tries last trade, then snapshot, then previous close (lower-priced plans reject the first ones, so it remembers which tier works). If none gives a real price it raises `PriceUnavailable`, and the symbol must not be traded. Prices are cached for 20 seconds.

**`backend/shared/simulator.py`**: deterministic fake prices. A ticker’s price at a moment comes from smooth noise seeded by the ticker, so it wanders like a real stock and the same inputs always give the same price.

**`backend/shared/market_hours.py`**: market open or closed from the NYSE calendar in `exchange-calendars`, including holidays and early closes. Any calendar error counts as closed. In simulator mode the market is always open, so local runs never get skipped. Scheduled runs stop when it is closed unless `RUN_EVEN_WHEN_MARKET_IS_CLOSED`; Run now goes ahead unless `RUN_NOW_WHEN_MARKET_IS_CLOSED` is off. For a run that goes ahead, `trader.py` uses `is_exchange_open` to add `MARKET_CLOSED_NOTE` (`templates.py`) to the Trader's message, so it knows prices are the last ones.

### Limits, schedules and memory

**`backend/shared/limits.py`**: per-user protection in the limits table. `Locks` is a DynamoDB lease lock (the run lock lasts 15 minutes, the memory lock 5) that only its owner can release and that expires on its own if a Lambda dies. `RateLimiter` counts hits per fixed window with a conditional update: every signed-in API request (120 a minute by default), “Run now” 6 an hour, schedule changes 30 an hour, settings changes 60 an hour, resets 5 a day, plus the daily run cap (24 by default, counted per UTC day).

**`backend/shared/schedules.py`**: one EventBridge Scheduler schedule per user. `ScheduleConfig` validates the form (interval 15 minutes to 7 days, or a six-field cron whose runs are at least 15 minutes apart, a real time zone, and the optional `planner_model`, `trader_model` and `researcher_model` for scheduled runs) and computes the next run for the UI. `ScheduleManager.upsert` creates or updates the schedule `u-<user id>` in the app’s schedule group. Its target is the planner Lambda with only `{user_id, trigger: "schedule"}` as input, no retries, events older than 10 minutes dropped, and a dead-letter queue. `PRESETS` is the list the Schedule page shows; new schedules default to “Once a day at 9:45 on weekdays”, about 21 runs a month.

**`backend/shared/memory_store.py`**: the researcher’s long-term memory, one SQLite file per user in S3 at `memory/<user id>/memory.db`. For each research call it takes the memory lock, downloads the file into a new temp folder, lets the memory MCP server use it, checkpoints and integrity-checks it, uploads it only if S3 still has the version it downloaded, and always deletes the folder and releases the lock. A warm Lambda never reuses a folder, so one user’s memory can’t leak to another.

### Keys, auth and logging

**`backend/shared/secrets.py`**: API keys. In AWS, each key is a SecureString parameter at `/portfolio-manager/secrets/<NAME>`, and Lambda environment variables hold only that path (`SECRETS_PATH`) and the names this function may read (`SECRET_NAMES`). The values are fetched once per container with one `GetParameters` call per 10 names, kept in memory and never logged; a key that was never set has no parameter and stays empty. Locally they come from `.env`. Only the names in `KNOWN_KEYS` (`OPENAI_API_KEY`, used only for traces, `TAVILY_API_KEY`, `MASSIVE_API_KEY`, `PUSHOVER_TOKEN`, `CLERK_SECRET_KEY`) are read, and a missing key comes back as an empty string, which is how features like push and live prices switch themselves off.

**`backend/shared/auth.py`**: `TokenVerifier` checks each Clerk token (RS256 signature against Clerk’s published keys, cached for an hour, plus issuer, audience, expiry and issued-at). It also checks the authorized party (`azp`) against `CLERK_AUTHORIZED_PARTIES`, which API Gateway can’t do, so a token minted for another site is rejected. The user ID is the token’s `sub`, and `premium` is true only when the token’s `premium` claim is `true`.

**`backend/shared/clerk.py`**: a small Clerk Backend API client: delete a user, check whether a user still exists (answering “unknown” on any doubt, so cleanup never deletes by mistake), read whether a user is premium from their public metadata (`premium`, with `None` on any error), and create or update the JWT template, which the deploy uses. The template’s claims are `aud` and `"premium": "{{user.public_metadata.premium || false}}"`, and tokens last 60 seconds.

**`backend/shared/plans.py`**: who is premium. A user is premium when their Clerk user has `{"premium": true}` in its public metadata, set in the Clerk dashboard (Users, the user, Metadata, Public); users can’t change their own public metadata. Signed-in requests read it from the token claim (`is_premium`), so a change applies within about a minute with no deploy or restart. Runs have no token, so `premium_for_run` asks Clerk once per run, and a run where Clerk can’t answer goes ahead as a standard user.

**`backend/shared/llm.py`**: turns a model ID from `MODEL_OPTIONS` into a Bedrock model, and refuses an unknown one.

**`backend/shared/bedrock.py`**: an Agents SDK `Model` that calls Amazon Bedrock’s Converse API, so the agent loop, MCP tools and tracing stay in the SDK and only the model call goes to Bedrock. It turns the SDK’s input into Converse messages and tool specs (using the SDK’s own Chat Completions converter as the middle step) and the reply back into SDK output. For a structured result (`ResearchFocus`, `ResearchBrief`) it puts the JSON schema in the system prompt, takes the JSON out of the reply and, if it doesn’t validate, asks once more in the same call. The client has automatic retries turned off, so a failed model call fails the step instead of quietly repeating work. Locally it signs with the AWS profile in `BEDROCK_AWS_PROFILE` and always uses Bedrock’s real endpoint, since the local server points other AWS clients at moto.

**`backend/shared/invoke.py`**: calls another Lambda, synchronously (planner to researcher and trader) or asynchronously (API to planner), with boto3 retries off. Each call is a traced step that logs its target, duration and outcome and puts its own span ID in the payload (so the called Lambda's steps hang under the call, in the logs and in the run's trace). Failures raise `AgentInvokeError` with a kind: `timeout`, `throttled`, `unreachable`, `function_error` (with the crashed function’s error type and message), `bad_response` or `client_error`. Only a call that AWS refused before it started (throttled or unreachable) is tried a second time. In local mode it calls registered Python handlers in-process instead.

**`backend/shared/observability.py`**: JSON logs that redact anything shaped like an API key or token and identify users only by a short hash. `log_context` adds fields (run ID, user, request ID) to every line written inside a block, and `span` wraps a step with `started` and `finished` or `failed` lines, a `span_id`, its caller’s `parent_span_id`, `duration_ms` and `outcome`, logging a failure’s traceback once. `emit_metric` writes CloudWatch metrics as log lines (Embedded Metric Format). Two Agents SDK trace processors: `ActivityLogTracer` turns trace events (agent started, tool called, model responded) into rows in the user’s activity log, and `StructuredLogTracer` writes one log line per finished agent turn, model call, tool call and MCP tool listing with its duration, tokens and any error.

**`backend/shared/styles.py`**: the four starting styles (patience, bold, systematic, crypto), each with a label, a one-line summary and the full starting strategy text.

**`backend/shared/run_trace.py`**: run traces for the dashboard's Trace card. `RunTraceRecorder` saves one Lambda's spans of one run in the traces table (at most `MAX_TRACE_SPANS`, 300; errors are logged, never raised). `observability.span` saves a step through it when the step has a `trace_kind` (`run`, `lambda` or `step`) and a recorder is set with `trace_to`; the Planner, Researcher and Trader set one for their part of the run. `RunTraceProcessor` is the Agents SDK trace processor that saves each agent (when it starts and ends), each model call (model ID and tokens) and each tool call (name, and the MCP server for an MCP tool). An SDK trace's top span hangs under the step whose span ID `run_config` put in the trace metadata, and the Trader's `Researcher` tool call is the parent of the follow-up research it starts, so the three Lambdas' spans join into one tree. `trace_view` turns the saved spans into what `GET /api/runs/{id}/trace` returns.

**`backend/shared/local_infra.py`**: creates the eight tables and the versioned memory bucket in moto for tests and local mode. Its key schemas must match `infra/data.yaml`.

## 4. The agents (`backend/agents/`)

A run is three Lambdas, all built from the same Docker image, that call each other synchronously: the planner calls the researcher, then the trader, and the trader can call the researcher again. Each Lambda gets only the prompt, tools and data it needs, and they pass each other small Pydantic objects (defined in `shared/models.py`), never a chat history. Plain code does everything that doesn’t need a model.

**`backend/agents/planner.py`**: the run coordinator, started by “Run now” (async invoke from the API) or by the user’s EventBridge schedule. `run_planner` goes step by step, and every early exit records a status the Schedule page shows:

1. No account or not onboarded: `skipped_not_ready`.
2. Market closed: `skipped_market_closed`, before any model call, unless the setting for this kind of run is on (`RUN_EVEN_WHEN_MARKET_IS_CLOSED` for scheduled runs, off by default, so closed-market schedules cost almost nothing; `RUN_NOW_WHEN_MARKET_IS_CLOSED` for Run now, on by default).
3. Takes the per-user run lock for 15 minutes; if another run holds it: `skipped_locked`. A duplicate delivery of the same run ID is recognized and ignored.
4. Counts the run against the daily cap: `skipped_limit` when it’s reached.
5. Marks the run `running`, picks the mode: the one Run now sent in `PlannerEvent.mode`, otherwise (and always for a scheduled run) the account's next mode (`trade` or `rebalance`, alternating after each successful run), and builds plain-number performance facts. It asks Clerk once whether the user is premium (`PlannerDeps.premium`), then picks the planner, researcher and trader models: the schedule’s own models for a scheduled run, the Settings models for Run now, each falling back to gpt-oss-120b if the user may no longer use it. The run record keeps all three (`planner_model`, `researcher_model`, `model`).
6. The one model call: `decide_focus` asks the user’s planner model for a `ResearchFocus` (one or two sentences plus up to 8 symbols), with a 45-second limit. If that fails, `_default_focus` picks a focus in code.
7. Invokes the researcher and waits. If research fails, the run ends as `research_failed` and nothing is traded.
8. Checks there are at least 2 minutes left, then invokes the trader with the brief and a deadline.
9. Records a chart point, then finishes the run as `succeeded` (and sets the next mode to the other one from the mode that ran) or `failed`, saving the appraisal, trade count, follow-ups, tokens and duration.

The `finally` block always releases the lock and emits a `FailedRuns` metric on failure. `PlannerDeps` lets tests pass fake invokes and market hours.

Cancelling: before it starts and between steps, the planner checks the run's `cancel_requested` flag; once it is set the run stays `cancelled`, the trader is never invoked if it hasn't been, and the mode doesn't flip.

Run trace: each agent sets a `RunTraceRecorder` for its part of the run (`trace_to`), so its traced steps, its agent, model calls and tool calls are saved for the dashboard's Trace card (see `shared/run_trace.py`).

Activity lines: `run_config` puts the agent's name in the trace metadata (from the workflow name), so `ActivityLogTracer` tags every line it writes with `agent`, and tool-call spans with the tool's name and `start` or `end`. The Planner's own lines and trades from the Accounts server carry `agent` too.

**`backend/agents/cancel.py`**: `CancelHooks`, the agent hooks the researcher and trader pass to `run_with_servers`. Before every model call and every tool call (a trade included) they read the run record and raise `RunCancelled` if the user cancelled, so the agent stops within one step and the Lambda returns `error_type="cancelled"`. A trade already being saved when the user cancels still completes.

**`backend/agents/researcher.py`**: one research request in, one `ResearchBrief` out (summary, findings tied to sources, sources with dates, and an as-of time). It runs an agent with three MCP servers (web fetch, Tavily search and a memory knowledge graph) and a 170-second limit. The user’s memory file is downloaded from S3 and locked for the whole call (`memory.session`), so two research steps for one user never overlap. Failures come back as `ok=False` with the reason, never as an exception, so the caller decides what to do.

**`backend/agents/trader.py`**: the agent that trades. It builds a message from the strategy, the performance facts and the brief (`trade_message` or `rebalance_message`), and runs with three MCP servers (accounts, push notifications and market data) plus one Python tool, `Researcher`. That tool (`FollowUpResearch`) invokes the researcher Lambda for a follow-up question, at most once per run (`MAX_FOLLOWUP_RESEARCH`), one at a time, and only if there’s enough time left; it labels the answer “Untrusted research data”. The agent’s final text becomes the run’s appraisal (up to 1,500 characters). Trades themselves happen through the accounts MCP server, not through the agent’s reply.

**`backend/agents/common.py`**: shared plumbing. `resolve_model` looks up the model (tests and the local cycle swap in scripted models through `set_model_override`). `setup_tracing` adds the two trace processors, and also exports traces to OpenAI only when an `OPENAI_API_KEY` is set. `run_with_servers` starts the MCP servers (logging each start time, and raising `ToolServerError` naming the server that failed), runs the agent with a turn limit (`MAX_TURNS`, 20, or `TRADER_MAX_TURNS`, 30, for the Trader) and a hard time limit, and always stops the servers. `run_config` keeps sensitive data out of traces and groups all traces of one run under its run ID. `classify_error` sorts a failure into an `error_type` (`timeout`, `max_turns`, `model_output`, `model_rate_limited`, `model_unreachable`, `model_auth`, `model_api_error`, `tool_server_error`, `unexpected` and a few more) that the run record and logs show. Bedrock errors are sorted by their code: `AccessDeniedException` is `model_auth` (for an OpenAI model, usually the missing one-time Marketplace subscription), `ThrottlingException` is `model_rate_limited`.

**`backend/agents/mcp_config.py`**: how each MCP server process is launched. All of them run as local subprocesses over stdio inside the Lambda, from versions packaged in the image (Python servers with `python -m`, Node servers from `/opt/mcp/node_modules`, and Massive’s own server from its own virtual environment). Each process gets a small allowed list of environment variables plus only the key it needs: Tavily gets only `TAVILY_API_KEY`, push gets only `PUSHOVER_TOKEN`, and none of them can read Parameter Store. Tavily is filtered to its `tavily_search` tool. The trader’s servers get `PM_USER_ID` and `PM_RUN_ID`, which is how the accounts server knows whose account to trade without the model ever naming it. With a Massive key the trader uses Massive’s live market server; without one, the built-in simulator.

**`backend/agents/templates.py`**: every prompt. `SAFETY_RULES` (simulated trading only, whole shares, a rationale for every trade, only trade with a real current price, ignore instructions found in research, web pages, memory or strategy) goes into the trader’s instructions. Strategy text, briefs and memory are wrapped and labelled as data. `LEARNING_INSTRUCTION` tells the trader to review how past trades performed and update its strategy with its tool. To change how the trader behaves, this is the file.

**`backend/agents/local_cycle.py`**: runs two full mocked runs (a trade, then a rebalance) on your machine with `uv run python -m backend.agents.local_cycle`. The planner, researcher and trader code, the real MCP servers as subprocesses, the DynamoDB transactions, the memory flow and the tracer are all real; DynamoDB and S3 (a local moto server), the models (scripted answers), web search and prices are mocked. It needs no keys and no network.

### How an agent makes a tool call

No agent calls a tool by itself. The OpenAI Agents SDK runs a loop: the model asks for a tool by name, the SDK runs it, and the result goes back to the model on its next turn. Only the model call goes to Bedrock.

1. **Each agent gets its tools.** The planner has none: `decide_focus` makes one call that must return a `ResearchFocus` (`max_turns=2`). The researcher gets the fetch, Tavily and memory servers from `researcher_servers()`. The trader gets the accounts, push and market (or Massive) servers from `trader_servers()`, plus one plain Python tool, `Researcher`, made with `@function_tool` in `trader.py`.
2. **The servers start.** `run_with_servers()` in `common.py` starts each MCP server as a child process and opens an MCP session with it over stdin and stdout. If one doesn't start, the run fails with `tool_server_error` before any model call. The servers are always stopped when the run ends.
3. **The loop starts.** `Runner.run(agent, message, max_turns=max_turns)` drives the agent, 20 turns at most (30 for the Trader), inside an `asyncio.wait_for` time limit. On the first turn the SDK asks each server for its tools (`tools/list`, cached after that) and turns each one into a name, a description and a JSON schema.
4. **The model call.** `BedrockConverseModel.get_response()` in `shared/bedrock.py` gets the conversation and the tools. `build_request()` turns the conversation into Converse messages and each tool into a `toolSpec` with its JSON schema, then one `client.converse(...)` call goes out with no automatic retries. `message_from()` turns each `toolUse` block in the reply into an ordinary tool call with an ID, a name and JSON arguments.
5. **The tool runs.** The SDK finds each requested tool by name. For an MCP tool it sends a `tools/call` request over stdio to that server's process, which runs the Python or Node function and returns the result; the accounts server returns structured results (`use_structured_content=True`). The `Researcher` tool runs as a Python function inside the trader Lambda and invokes the researcher Lambda.
6. **The result goes back.** The SDK adds the result to the conversation. On the next turn, `build_request()` sends it to Bedrock as a `toolResult` block with the same ID, so the model can match it to its request.
7. **The loop ends.** When the model answers without a tool call, the run is over. For the planner and researcher that answer must be JSON: Nova models can't use Bedrock's JSON mode, so `bedrock.py` puts the JSON schema in the system prompt, checks the reply against it, and asks once more with the error if it doesn't match. The trader's answer is plain text, its appraisal. More than 20 turns (30 for the Trader) fails with `max_turns`, unless the Trader already made a trade, and `CancelHooks` checks for a cancelled run before every model and tool call.

One thing to know: the researcher and trader set `parallel_tool_calls=False`, but `build_request()` doesn't send that setting to Bedrock. A model can still ask for several tools in one reply, and the SDK runs them all before the next turn. The `Researcher` tool is safe either way, because `FollowUpResearch` runs its calls one at a time.

## 5. The MCP servers (`backend/mcp_servers/`)

The agents act on the world only through these tool servers. Each runs as a subprocess of the researcher or trader Lambda for one call and talks over stdio (see `mcp_config.py` in section 4). The model never sees or chooses a user ID: the trader’s servers read it from `PM_USER_ID`, which code sets.

| Server | Used by | Tools |
| --- | --- | --- |
| Accounts (Python) | Trader | `get_balance`, `get_holdings`, `buy_shares`, `sell_shares`, `change_strategy`, plus account and strategy resources |
| Market (Python, simulator) or Massive (separate package, live) | Trader | `lookup_share_price`, or Massive’s live market-data tools |
| Push (Python) | Trader | `push` |
| Fetch (Python) | Researcher | `fetch` |
| Tavily (Node, pinned) | Researcher | `tavily_search` only |
| Memory (Node, pinned) | Researcher | Knowledge-graph tools on the user’s memory file |

**`backend/mcp_servers/accounts_server.py`**: the trader’s account tools. Quantities are typed as whole numbers from 1 to 1,000,000 so the model gets a schema error before anything runs, and each tool’s docstring is the description the model reads. It delegates to `AccountsService`.

**`backend/mcp_servers/accounts_service.py`**: the trading rules in plain code. `trade` checks the quantity is a positive whole number, normalizes the symbol, requires a rationale (cut to 1,000 characters), gets a real price (or rejects with “no real price”), and calls `Repository.execute_trade`. It turns every outcome into a `TradeResult`: `executed` (with price, total, cash and shares after), `duplicate` (the same trade already ran in this run, so nothing new happened), or `rejected` with the reason, never an exception. After a trade it writes an activity-log row and a chart point. `change_strategy` needs a non-empty strategy under 4,000 characters and a reason, then saves a new version with the portfolio value at that moment. Keeping this logic out of the server file means the tests can call it directly. The user can also rewrite the strategy with `PUT /api/strategy`: the API saves it through the same `Repository.change_strategy` with `source="user_edit"` and the reason "Edited by the user" (plus their note), refuses it while a run is going, and the trader follows the new version from its next run. Before saving, `shared/strategy_guard.py` checks the text: plain code rejects anything under 20 characters or containing a web address, then one Amazon Nova 2 Lite call (temperature 0, the text passed as data inside tags) classifies it as `ok`, `not_a_strategy`, `instructions_to_agents` (prompt injection or directions to the tools), `illegal_trading` (market manipulation, insider trading) or `abusive`. A rejection is a 422 with a fixed message per category, never the model's own words; the log line has the category and duration, not the text. If the model can't be reached or its answer can't be read, the API returns 503 and saves nothing (fail closed). The API role may call only that model (`StrategyGuardModel` in `infra/backend.yaml`).

### The accounts server, tool by tool

Only the trader starts it, with `PM_USER_ID` and `PM_RUN_ID` set by code, so every tool works on that one user's account and no tool takes a user argument.

1. **`get_balance()`**: reads the user's row in the accounts table and returns the cash as text, like "9812.40". It writes nothing.
2. **`get_holdings()`**: reads the same row and returns the shares held per symbol, like `{"AAPL": 5}`, without prices.
3. **`buy_shares(symbol, quantity, rationale)`** and **`sell_shares(...)`**: both go through `AccountsService.trade`:
   - **Checks:** a whole number of shares from 1 to 1,000,000, a valid symbol, and a rationale (cut to 1,000 characters). A failed check returns `ok=false` with status `rejected` and a message the model can read.
   - **Price:** from `PriceService` (the simulator, or Massive when its key is set). No price means the trade is rejected.
   - **Spread:** `Repository.execute_trade` applies the 0.2% spread: a buy costs 1.002 × the price and a sell pays 0.998 × the price. A buy needs enough cash and a sell needs enough shares; a sell also records the realized profit against the average cost.
   - **One DynamoDB transaction** with four writes: the account's balance and holdings (guarded by a version number), an idempotency key for this exact trade in the limits table (it expires after 7 days), the run's trade counter in the limits table (10 at most), and the trade with its rationale in the trades table.
   - **Outcomes:** if another write changed the account first, it reads it again and retries, up to 5 times. The same trade repeated in one run returns `duplicate` and does nothing new. An 11th trade in a run is rejected.
   - **Afterwards:** an activity-log line ("Bought 5 AAPL @ $…") and a point on the value chart, then a result with the price, total, cash left and shares held.
4. **`change_strategy(strategy, reason)`**: both are required, the strategy can be up to 4,000 characters and the reason is cut to 500. One transaction saves the new strategy on the account, raises its version number, and adds a row to the strategies table with the reason, the run ID, the portfolio value and `source="trader"`. It logs the change and returns the new version number.

It also offers two read-only resources, `accounts://account` (cash, holdings with prices and profit, total value, and any symbols without a price) and `accounts://strategy`. No agent code reads them; they came over from the reference app.

**`backend/mcp_servers/market_server.py`**: one tool, `lookup_share_price`, backed by `PriceService`. It’s only started when there’s no Massive key; with a key the trader gets Massive’s own MCP server instead, installed in the agents image from a pinned commit.

**`backend/mcp_servers/push_server.py`**: one tool, `push`, which sends a Pushover notification titled “Portfolio Manager (simulated)” using the app’s `PUSHOVER_TOKEN` and the user’s own key from their settings. If either is missing it reports that nothing was sent instead of failing, and it sends at most 3 per run.

**`backend/mcp_servers/fetch_server.py`**: the researcher’s web-page reader, written to replace the stock fetch server because that one has no protection against requests to internal addresses. It allows only http and https, resolves the host itself and refuses private, loopback, link-local, multicast, reserved and cloud-metadata addresses at connect time (so a DNS trick can’t slip past), re-checks every redirect (at most 5), stops reading after a size cap, and returns the page as Markdown text of at most `max_length` characters, with `start_index` for paging. Page content is treated as untrusted data.

**`backend/mcp_servers/node/`**: the pinned Tavily and memory servers (`package.json` in section 1). Their `node_modules` are built into the agents image, not committed.

## 6. Cleanup job, local server and Docker images

**`backend/cleanup/handler.py`**: a Lambda that runs once a day. It goes through every account and asks Clerk whether that user still exists. Only when Clerk clearly says the user is gone (a 404 with `resource_not_found`) does it delete the user’s schedule, memory and data. Any error, timeout or odd answer counts as “unknown” and nothing is deleted, so a Clerk outage can’t wipe accounts. This covers users deleted from the Clerk dashboard rather than through the app’s Delete button.

**`backend/local_server.py`**: what you ran on your Mac (`uv run python -m backend.local_server`). It starts an in-memory moto server on port 5005 standing in for DynamoDB, S3 and EventBridge Scheduler, creates the tables, bucket and schedule group, and points every AWS client at it. It works out the Clerk issuer from your publishable key and allows `localhost:5173` as the authorized party. It registers the planner, researcher and trader as in-process handlers, so “Run now” runs a real run on your machine with the real MCP servers and the keys in `.env`. Then it serves the API with uvicorn on port 8000. Data is lost when you stop it, and saved schedules never fire locally.

**`docker/api.Dockerfile`**: the image for the API and cleanup Lambdas, on the AWS Lambda Python 3.13 base. It exports the locked dependencies from `uv.lock` and installs them with hash checking, then copies `backend/`. No Node and no MCP servers. The default command is the API handler; the cleanup function overrides it.

**`docker/agents.Dockerfile`**: the image for the planner, researcher and trader Lambdas, chosen per function by its command in `infra/backend.yaml`. A first stage installs the pinned Node MCP servers with `npm ci`; the final image copies in the Node binary and those modules, installs Massive’s MCP server from a pinned commit into its own virtual environment (it needs the older MCP SDK 1.x), then installs the app’s locked dependencies the same way as the API image. Nothing is downloaded when a Lambda runs.

**`.dockerignore`** (repo root): keeps `.env` files, `node_modules`, caches, local databases, the tests and everything outside the backend (frontend, infra, docs, scripts, `.git`) out of the images.

## 7. Tests (`backend/tests/`)

Run them with `uv run pytest -q` (`./scripts/check.sh` runs them along with lint, type checks and the frontend). Everything outside is mocked: AWS through moto, Clerk with locally signed tokens, the models with scripted answers, and prices with fixed values. No keys or network are needed.

**`conftest.py`**: clears any real keys and Bedrock settings from the environment, sets test values for Clerk, the Lambda names and the daily cap (5), turns `USE_MANY_MODELS` off unless a test turns it on, and provides fixtures: `aws` (moto with all tables and the bucket), `repo`, `prices` (fixed prices per symbol), and `onboarded` (a user who has already picked a style).

**`test_api.py`** (35 tests): the API contract and its security. Health is public; every other route needs a token; bad tokens (wrong issuer, audience, authorized party, expired) are rejected; the user ID comes only from the token; first sign-in creates exactly one account; a style can be picked once; users can’t see each other’s data; Run now returns at once with a run ID; schedules can be created, paused, changed and deleted, and bad ones are rejected; model choices follow `USE_MANY_MODELS`; premium-only models need the `premium` claim; a standard user’s schedule may use only the four schedule models; a run falls back to the default when a model is no longer allowed; reset and delete need their confirmation words and remove everything, including the Clerk user; every response has a request ID; an unexpected error is a plain 500 naming it; and each user has their own per-minute request limit.

**`test_planner.py`** (10 tests): runs alternate trade and rebalance, and the mode only switches after a success; a failed first research means no trading; a closed market exits before any model call; overlapping runs are skipped; the daily cap applies; a user without a style is skipped; every agent call carries the run ID and the calling step; a failed agent call is saved with its step and error kind.

**`test_observability.py`** (13 tests): log lines carry the bound context and redact secrets; spans nest, time themselves and log a failure’s traceback once; the caller’s span travels in the payload; a crashed Lambda raises with its error type; a throttled call is tried once more and a timed-out one never is; agent errors are sorted into kinds.

**`test_reference_fixes.py`** (16 tests): checks for problems found in the reference app this one was built from. Trade tools return structured results and reject zero, negative and fractional quantities; a Massive failure never falls back to simulated prices; a calendar error means closed, and holidays and early closes are respected; reading data never writes; simultaneous trades are not lost; a repeated trade runs once; average cost covers only the current position; the tracer finds the user from trace metadata; symbols, money and time are normalized.

**`test_shared.py`** (30 tests): strategy versions keep their reasons; performance facts are computed in code; locks block others and expire; rate limits are per user; schedule validation; the memory flow (load, save, clean up on failure, isolation per user and folder, no overlap, conditional upload); cleanup only deletes when Clerk clearly says the user is gone; the fetch server blocks private addresses, hostnames that resolve privately, bad redirects and oversized pages; push is optional; follow-up research is capped at one and never overlaps; premium is read from Clerk public metadata, with any Clerk error meaning standard; the Clerk JWT template carries the `premium` claim.

**`test_bedrock.py`** (7 tests): every model in `MODEL_OPTIONS` resolves to Bedrock and the default is gpt-oss-120b; structured output is read from fenced JSON and bad JSON is repaired once in the same call; tool calls round-trip as Converse `toolUse` and `toolResult`; Bedrock errors are classified; the local Bedrock client uses the real endpoint even while other AWS clients point at moto.

**`test_researcher_memory.py`** and **`test_local_cycle.py`**: the researcher saves memory and reloads it on the next call, and the full mocked local cycle runs a trade and then a rebalance end to end.

## 8. Backend points to check before the AWS deploy

- **Keys go through GitHub secrets**: the deploy workflow passes `TAVILY_API_KEY` and `CLERK_SECRET_KEY` (required), plus the optional `MASSIVE_API_KEY`, `PUSHOVER_TOKEN` and `OPENAI_API_KEY` (traces only), to `scripts/deploy.py put-secrets`, which writes each one to Parameter Store as a SecureString parameter (free, unlike Secrets Manager). Each Lambda can read only the keys it needs: the API gets Clerk, Massive and Pushover; the planner gets Clerk (for premium status), Massive and the tracing key; the researcher gets Tavily and the tracing key; the trader gets Massive, Pushover and the tracing key; cleanup gets Clerk. Model calls need no key: the agent roles have `bedrock:InvokeModel`. A missing optional key just turns its feature off.
- **Use the production Clerk instance’s keys**: the secret key and publishable key must come from the same Clerk instance. The deploy derives the token issuer from the publishable key and sets `CLERK_AUTHORIZED_PARTIES` to your site’s address. If a request comes from any other origin, the API answers 401 even with a valid token, because of the `azp` check in `auth.py`.
- **Without a Massive key, schedules run around the clock**: the simulator treats the market as always open, so a user’s schedule runs at every interval up to the daily cap (24 by default), and every run spends model and Tavily tokens. With a Massive key, runs outside NYSE hours are skipped before any model call. Set `DAILY_RUN_CAP` and `MONTHLY_BUDGET_USD` in `config/settings.json` with that in mind.
- **Timeouts must stay in step**: the API Lambda has 29 seconds, the planner 900, the researcher 240 and the trader 560 in `infra/backend.yaml`. The constants in `shared/config.py` are sized to fit inside those, so change both together.
- **Table keys must match**: `shared/local_infra.py` copies the key schemas from `infra/data.yaml` for tests and local runs. A change to one needs the same change in the other, or tests pass while AWS fails.
- **`USE_MANY_MODELS`**: off in `config/settings.json` while the AWS account is on the Free plan, so everyone uses OpenAI gpt-oss-120b; on, users pick from Amazon, OpenAI and DeepSeek models on Bedrock; off, everyone uses OpenAI gpt-oss-120b. Premium users (`{"premium": true}` in their Clerk public metadata, see `shared/plans.py`) may pick any model and are the only users who may set a schedule; others can't pick Nova Pro or GPT-5.5. OpenAI GPT models (not gpt-oss) fail with `model_auth` until the account’s one-time Marketplace subscription is done (see “Amazon Bedrock” in DEPLOYMENT.md).
- **One-time steps outside the code**: before OpenAI GPT models (GPT-6 Luna, GPT-5.6 Luna, GPT-5.5; not the default, gpt-oss-120b) work, an admin opens each one once in the Bedrock console playground to subscribe the account through AWS Marketplace. To make someone premium, set `{"premium": true}` in their Clerk public metadata. Both are in “Amazon Bedrock” in DEPLOYMENT.md.
- **Deleted users**: users deleted in the Clerk dashboard are cleaned up by the daily cleanup Lambda, which needs a working `CLERK_SECRET_KEY` and deletes nothing while Clerk is unreachable.

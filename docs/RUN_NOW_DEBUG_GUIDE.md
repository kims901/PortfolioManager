# Portfolio Manager: Run now debugging guide

Written Dec 24, 2026, for `main` at commit `00c27f6` (after PR #12). Start here when a Run now misbehaves: it follows one run from the button to the final status, then shows how to debug it on your Mac and on AWS.

## At a glance

A click on **Run now** returns in about a second with a run ID; all the agent work happens afterwards in the Planner Lambda while the page polls every 3 seconds. Line numbers below are for `main` at commit `00c27f6` (after PR #12).

1. **Browser** sends `POST /api/runs` with a Clerk token (`Home.tsx`, `hooks.ts`, `api.ts`).
2. **API Lambda** checks the token, the per-user limits, onboarding and the run lock, saves a `queued` run, starts the Planner without waiting, and answers 202.
3. **Planner** takes the run lock, picks the models (asking Clerk if the user is premium), marks the run `running`, and makes one small Bedrock call to choose the research focus.
4. **Researcher** (called by the Planner, which waits) searches with Tavily and Fetch, reads and updates the user’s memory, and returns a `ResearchBrief`.
5. **Trader** (called by the Planner, which waits) reads prices, trades through the Accounts MCP server, may ask the Researcher one follow-up question, and returns an appraisal.
6. **Planner** saves the final status, releases the lock, and the page stops polling when the run is no longer `queued` or `running`.

The fastest way to watch all of this without any keys is `uv run python -m backend.agents.local_cycle`, which runs two full mocked runs and prints every step as JSON (see Debugging on your Mac).

## Run now call flow, step by step

Each row is one step in the order it runs; the last column is what you see when that step stops the run. Paths are from the repo root.

**In the browser and at the edge**

| # | Where | What happens | When it stops here |
| --- | --- | --- | --- |
| 1 | `frontend/src/pages/Home.tsx:14-30` `RunNowButton` | The button calls `run.mutate()` (line 20). It is disabled while `active_run` is set or the request is pending. | Red text under the button with the API’s `detail` message (line 23-27) |
| 2 | `frontend/src/hooks.ts:77-88` `useRunNow` | Sends `POST /api/runs`; on success it refreshes `activity`, `runs` and `portfolio` (lines 83-85). |  |
| 3 | `frontend/src/api.ts:204-213` `useApi`, `184-201` `request` | Gets a Clerk token from the `portfolio-manager` JWT template (line 208), adds `Authorization: Bearer`, turns any non-2xx into `ApiError(status, detail)`. | Any 4xx or 5xx shows as the red message |
| 4 | Local: `frontend/vite.config.ts:12`. AWS: CloudFront `/api/*` to API Gateway | Vite proxies `/api` to `127.0.0.1:8000`. In AWS, API Gateway throttles `POST /api/runs` to 1 a second, burst 3 (`infra/backend.yaml:863-865`), and its JWT authorizer checks issuer, audience and expiry. | 401 or 429 that never reaches the Lambda; only the API access log shows it (`authError` field) |

**In the API Lambda**

| # | Where | What happens | When it stops here |
| --- | --- | --- | --- |
| 5 | `backend/api/handler.py:9`, `backend/api/app.py:80-111` `observe` | Mangum hands the request to FastAPI. The middleware sets `request_id` (also returned as `X-Request-ID`) and writes one `request` access line with route, status and duration. | Unexpected error: 500 “Something went wrong. Reference: \<request\_id>” and a traceback in the API log |
| 6 | `backend/api/deps.py:64-85` `current_user`, `backend/shared/auth.py:61-92` `verify` | Checks the token again (RS256, audience, issuer, `azp`, `sub` starts with `user_`), reads the `premium` claim, then counts the request against `API_REQUESTS_PER_MINUTE` (120) in `limits.py:118-131`. | 401 “Sign in required” (log line `sign-in rejected` with the reason); 429 “Too many requests” |
| 7 | `backend/api/app.py:303-305` | Account must be onboarded. | 409 “Pick a starting style first” |
| 8 | `app.py:306-307`, `_active_run` at `131-135` | No run lock held, and none of the last 3 runs is `queued` or `running`. | 409 “A run is already in progress” |
| 9 | `app.py:308`, `limits.py:24-29, 108-116` | Run now limit: 6 an hour per user. | 429 “Rate limit reached” with `Retry-After` |
| 10 | `app.py:309-310` | Today’s runs must be under `DAILY_RUN_CAP` (24). | 429 “Daily limit of 24 agent runs reached.” |
| 11 | `app.py:311-312` | New `r-…` run ID; the run is saved with `status=queued`, `trigger=run_now`. |  |
| 12 | `app.py:313-316`, `backend/shared/invoke.py:166-181` `invoke_async` | Starts the Planner with `InvocationType=Event` (fire and forget), payload `{user_id, trigger, run_id, parent_span_id}`. Locally it starts a thread instead. | 503 “Could not start the run”; the run is saved as `failed` (lines 317-320) |
| 13 | `app.py:321` | Returns 202 `{run_id, status: "queued"}`. |  |

Run now itself does no model or premium check. The model is checked when the user saves Settings (`_check_model`, `app.py:389-398`: 400 or 403), and checked again by the Planner in step 18.

**In the Planner Lambda** (`backend/agents/planner.py`)

| # | Where | What happens | When it stops here (run status) |
| --- | --- | --- | --- |
| 14 | `handler` 309-316, `run_planner` 107-117 | Validates `PlannerEvent`, sets up the trace processors (`common.py:54-68`), opens the `run` span with the API’s span as parent. | Bad payload: Lambda error, run stays `queued` (see Failure signatures) |
| 15 | 133-137 | Account exists and is onboarded. | `skipped_not_ready` |
| 16 | 139-141 | Market hours. Simulated prices count as always open (`market_hours.py:49-52`); with a Massive key the real exchange hours apply unless `RUN_EVEN_WHEN_MARKET_IS_CLOSED=True`. | `skipped_market_closed`, before any model call |
| 17 | 143-148, lock in `limits.py:44-87` | Takes the per-user run lock for 15 minutes. | `skipped_locked` |
| 18 | 152-156 | Mode comes from `next_mode`. Models from `user_models` (`config.py`), with premium from Clerk’s API (`plans.py:37-45`, `clerk.py:50-62`). If Clerk can’t answer, the run continues as standard and logs `premium status unavailable`. |  |
| 19 | 160-164 | Counts the run against the daily cap. | `skipped_limit` |
| 20 | 166-180 | Run saved as `running` with mode, models and `started_at`; activity log line “Run started (trade)”. |  |
| 21 | 182-192, `decide_focus` 79-94 | One Bedrock call (max 2 turns, 45 s) returns a `ResearchFocus`. Any error falls back to a focus chosen in code (`_default_focus` 65-76) and the span ends with `outcome=fallback`. | Never stops the run |
| 22 | 194-227 | Calls the Researcher and waits (see the next section). | `research_failed`, no trades |
| 23 | 229-247 | Needs at least 120 s left of the Planner’s 855 s budget, then calls the Trader and waits. | `failed`, error “trade step: TimeoutError…” |
| 24 | 248-279, `db.py:440-454` `finish_run` | Saves a portfolio value point, then the final status. On success `next_mode` flips (trade to rebalance and back) and `latest_appraisal` is saved. | `failed` with the Trader’s `error` and `error_type` |
| 25 | 281-306 | Any other exception: `failed` with “\<stage> step: …”. Always releases the lock, emits `FailedRuns` on failure, and logs `run finished`. | `failed` |

**Model calls** go through `backend/shared/bedrock.py:95-171` `BedrockConverseModel.get_response`: the Converse call is at line 131, and if a structured answer doesn’t validate it asks once more in the same call (line 145). The client has no automatic retries and a read timeout of 90 s (45 s for the focus) (`bedrock.py:63-85`). Bedrock errors are sorted into `error_type`s in `backend/agents/common.py:104-143`.

**UI polling**

| # | Where | What happens |
| --- | --- | --- |
| 26 | `hooks.ts:41-49` `useActivity` | `GET /api/activity?last_n=60` every 3 s, only while `active_run` is set and the tab is visible. |
| 27 | `hooks.ts:61-70` `useRuns` | `GET /api/runs?limit=20` every 3 s while a run is active. Portfolio and trades refresh every 30 s. |
| 28 | `app.py:251-267` `activity` | Returns the last activity log lines (trace processor and trade lines, with `run_id`) and `active_run` from the last 3 runs. |
| 29 | `app.py:362-367` | `GET /api/runs/{run_id}` returns the whole run record: status, focus, brief, appraisal, `error`, `error_type`, tokens, duration. This is the first thing to open when a run fails. |

When the newest runs are no longer `queued` or `running`, `active_run` is null, polling stops and the button comes back.

## Run now sequence

```mermaid
sequenceDiagram
  participant B as Browser (Home.tsx, hooks.ts)
  participant G as API Gateway
  participant A as API Lambda (app.py)
  participant D as DynamoDB
  participant P as Planner Lambda
  B->>G: POST /api/runs + Clerk token
  G->>A: request (JWT checked, throttled)
  Note over A: token, 120 a minute, onboarded,<br/>run lock, 6 an hour, 24 a day
  A->>D: put_run status=queued
  A-)P: invoke_async (Event), no wait
  A-->>B: 202 run_id, status queued
  P->>D: run lock, status=running
  Note over P: focus, research, trade (next diagram)
  P->>D: finish_run, release lock
  loop every 3 s while active_run is set
    B->>A: GET /api/activity, GET /api/runs
    A->>D: read logs + last 3 runs
    A-->>B: logs + active_run
  end
  Note over B: active_run is null: polling stops, Run now is enabled again
```

The API’s work ends at the 202; everything after the dashed return line happens in the Planner while the page polls.

## How the agents call and coordinate

The Planner is the only coordinator: it calls the Researcher, waits for the brief, then calls the Trader with it and waits. The agents never share a conversation; they pass short Pydantic objects (`backend/shared/models.py`), and everything else (account, trades, strategy, memory) they read from DynamoDB and S3 themselves.

**The calls**

| Call | Code | Kind | Payload in, answer out | Wait limit |
| --- | --- | --- | --- | --- |
| API to Planner | `app.py:316`, `invoke.py:166` | Async (`Event`) | `PlannerEvent` {user\_id, trigger, run\_id, parent\_span\_id}; no answer | 10 s to hand over |
| Planner to Researcher (initial) | `planner.py:195-210`, `invoke.py:132` | Sync (`RequestResponse`) | `ResearchRequest` {user\_id, run\_id, request text, model, purpose=initial, parent\_span\_id} to `ResearchResponse` {ok, brief, error, error\_type, duration\_s, tokens} | 250 s |
| Planner to Trader | `planner.py:230-246` | Sync | `TraderRequest` {user\_id, run\_id, mode, model, researcher\_model, brief, deadline\_epoch, parent\_span\_id} to `TraderResponse` {ok, appraisal, trades, followups, error, error\_type, duration\_s, tokens} | up to 570 s |
| Trader to Researcher (follow-up) | `trader.py:54-103` `FollowUpResearch` | Sync, run as the Trader’s `Researcher` tool | `ResearchRequest` with purpose=followup; the brief goes back to the model as JSON headed “Untrusted research data” | 250 s |
| Agent to MCP servers | `backend/agents/mcp_config.py:62-118` | stdio subprocess per server | Researcher: fetch, tavily (only `tavily_search`), memory. Trader: accounts, push, market (simulator) or massive | 60 s per tool session |

The `brief` is the only research the Trader gets up front; the focus and brief are also saved on the run record, so you can see them in `GET /api/runs/{run_id}`. Trades never pass through the Trader’s answer: the Accounts MCP server (`accounts_service.py:77-118`) writes each trade straight to DynamoDB with `Repository.execute_trade` (a transaction with a version check and an idempotency key), and the Trader later counts the run’s trades (`trader.py:164`).

**Coordination rules**

- **One run per user:** the run lock (`lock#run`, 15 min) is taken by the Planner and released in its `finally`.
- **One research step per user at a time:** the Researcher locks the user’s memory file for the whole call (`memory_store.py:106-121`), downloads the SQLite file from S3, and uploads it afterwards. A second caller waits up to 20 s, then fails with `MemoryBusy`.
- **At most 1 follow-up:** `MAX_FOLLOWUP_RESEARCH = 1` (`config.py:61`), calls are serialised with an `asyncio.Lock`, and a call is refused when fewer than 300 s are left before the Trader’s deadline. A refusal or failure is returned to the model as text, and the Trader carries on. Note: the prompts in `templates.py:71, 143, 159` still say “at most twice”, so a second request will be refused with “Research limit reached”.
- **Deadlines flow down:** the Planner gives the Trader `deadline_epoch` (now + at most 540 s, and 15 s inside the Planner’s own budget); the Trader’s agent budget is that minus 20 s.

**Time limits** (all in `backend/shared/config.py:60-78` unless noted)

| Limit | Value |
| --- | --- |
| Planner Lambda / usable budget | 900 s / 855 s (`planner.py:51-52`) |
| Focus call | 45 s, 2 turns |
| Researcher agent / Lambda / caller’s wait | 170 s / 240 s / 250 s |
| Trader Lambda / agent | 560 s / deadline minus 20 s |
| One model call | 90 s |
| Agent turns | 20 (`max_turns` error above that) |
| MCP tool session | 60 s |

**Retries**

- Model calls: none (`total_max_attempts=1`), apart from one in-call repair when structured JSON doesn’t validate.
- Lambda calls: tried once more after 2 s only when AWS refused before the function started (`throttled` or `unreachable`, `invoke.py:95-111`). A timeout is never repeated.
- Planner async invoke: AWS retries are off (`MaximumRetryAttempts: 0`) and a failed delivery goes to the schedule dead-letter queue (`infra/backend.yaml:728-736`).
- Trades: a repeated identical trade in the same run comes back as `duplicate` and does nothing.

**Where errors are recorded**

| Place | What you find | How to read it |
| --- | --- | --- |
| Run record (DynamoDB runs table) | `status`, `error` (“research step: …”, “trade step: …”), `error_type`, tokens, duration | `GET /api/runs/{run_id}` |
| Activity log (logs table) | “Run started”, agent and tool start/end lines, trades, “Research failed; no trades this run” | The Home page activity panel, `GET /api/activity` |
| JSON logs (stdout locally, CloudWatch in AWS) | Every span’s `started` and `finished`/`failed` line with `duration_ms`, `outcome`, `error_type`, and the traceback | Next two sections |
| Metrics, namespace `PortfolioManager` | `FailedRuns`, `AgentCallErrors` (per target), `ApiErrors`, `RateLimited` | CloudWatch metrics and alarms |
| Planner dead-letter queue (SQS) | Planner starts that AWS could not deliver | SQS console |

Call failures carry a `kind`: `timeout`, `throttled`, `unreachable`, `function_error`, `bad_response`, `client_error` (`invoke.py:8-11`). Agent failures carry an `error_type`: `timeout`, `max_turns`, `model_output`, `guardrail`, `model_rate_limited`, `model_unreachable`, `model_auth`, `model_api_error`, `tool_server_error`, `setup_error`, `unexpected` (`common.py:104-143`).

## Agent coordination sequence

```mermaid
sequenceDiagram
  participant P as Planner
  participant M as Bedrock
  participant R as Researcher
  participant T as Trader
  participant S as MCP servers
  participant D as DynamoDB, S3
  P->>M: 1. choose focus (45 s)
  M-->>P: ResearchFocus
  P->>R: 2. ResearchRequest (waits up to 250 s)
  R->>D: lock memory, download from S3
  R->>S: tavily_search, fetch, memory
  R->>M: model turns (20 max)
  R->>D: upload memory, unlock
  R-->>P: ResearchResponse with the brief
  P->>T: 3. TraderRequest (brief, deadline)
  T->>M: model turns (20 max)
  T->>S: price, buy/sell, push
  S->>D: execute_trade transaction
  opt at most 1, only if 300 s are left
    T->>R: 4. follow-up (Researcher tool)
    R-->>T: brief, or failure text
  end
  T-->>P: TraderResponse (appraisal, trades)
  P->>D: 5. finish_run, release the lock
```

Solid arrows are calls and dashed arrows are answers; every call here waits for its answer. If step 2 fails, steps 3 and 4 never happen and the run ends `research_failed`.

## Debugging on your Mac

`backend/local_server.py` runs the API and all three agents in one Python process. DynamoDB, S3 and the scheduler are an in-memory moto server on port 5005 (data is lost when you stop it); Bedrock is the only real AWS service. The Planner runs in a background thread (`invoke.py:170-172`), and the Researcher and Trader are plain function calls registered at `local_server.py:78-93`. The MCP servers are real subprocesses, exactly as in Lambda.

**Settings**

| File | Variable | Why it matters for a run |
| --- | --- | --- |
| `.env` (repo root) | `CLERK_PUBLISHABLE_KEY` | Sets the token issuer for the local API |
| `.env` | `CLERK_SECRET_KEY` | The Planner’s premium lookup; without it every run is standard (log: `premium status unavailable`) |
| `.env` | `BEDROCK_AWS_PROFILE`, `BEDROCK_REGION` | The AWS profile that signs model calls; it needs `bedrock:InvokeModel` (run `aws sso login` first if it is an SSO profile) |
| `.env` | `TAVILY_API_KEY` | Required: without it the Researcher’s search fails |
| `.env` | `MASSIVE_API_KEY` | Optional. With it, real exchange hours apply, so on Dec 25 every run ends `skipped_market_closed` unless you also set `RUN_EVEN_WHEN_MARKET_IS_CLOSED=True` or leave the key empty |
| `.env` | `USE_MANY_MODELS`, `DAILY_RUN_CAP`, `API_REQUESTS_PER_MINUTE` | Model choice and limits, as in AWS |
| `frontend/.env.local` | `VITE_CLERK_PUBLISHABLE_KEY`, `VITE_CLERK_JWT_TEMPLATE` | Sign-in on `localhost:5173` |

**Three ways to run it**

1. **No keys at all:** `uv run python -m backend.agents.local_cycle` (VS Code: “Backend: mocked Planner cycle”). Real Planner, Researcher, Trader, MCP servers and DynamoDB transactions; scripted model answers and mocked search. It should end with `Local cycle: PASSED`.
2. **The whole app:** start “Backend: local server” in VS Code’s Run and Debug (or `uv run python -m backend.local_server`), then `cd frontend && npm run dev`, open `http://localhost:5173`, sign in and click Run now.
3. **One agent alone:** the scripts below.

**Where to put breakpoints**

| Stop at | File and line | What you see there |
| --- | --- | --- |
| Run now arrives | `backend/api/app.py:303` | The verified user and their account |
| The Planner is started | `backend/shared/invoke.py:171` | The payload handed to the Planner thread |
| Planner begins | `backend/agents/planner.py:133` | The event and the account |
| Models picked | `planner.py:157` | `model`, `researcher_model`, `mode` |
| Focus chosen | `planner.py:192` | `focus` (and whether it was the fallback) |
| Research back | `planner.py:211` | `research.ok`, `research.error`, `research.brief` |
| Trader back | `planner.py:247` | `trader.ok`, `trader.error_type`, `trader.trades` |
| Any run failure | `planner.py:282` | The exception and `stage` |
| Researcher agent | `backend/agents/researcher.py:81` and `89` | The request text; the parsed brief |
| Trader agent | `backend/agents/trader.py:155` and `163` | The prompt message; the appraisal |
| Follow-up research | `trader.py:65` | What the Trader asked and why it was refused |
| Every model call | `backend/shared/bedrock.py:131` | The Converse request (condition: `self.option.id == "openai.gpt-6-luna"`) |
| Every agent error | `backend/agents/common.py:108` | The raw exception before it becomes an `error_type` |

Three things to know while paused:

- **Timers keep running.** The Researcher gives up after 170 s and the Planner after 855 s from its start, whether or not you are paused. For long sessions raise `RESEARCHER_AGENT_TIMEOUT_S` and `TRADER_LAMBDA_TIMEOUT_S` in `backend/shared/config.py` on your machine, and don’t commit it.
- **MCP servers are separate processes.** Breakpoints in `backend/mcp_servers/` won’t stop in this debugger. Step through `AccountsService` from the tests instead, for example `uv run pytest backend/tests -k trade -q`.
- **SDK code is skipped.** The launch config has `"justMyCode": true`; set it to `false` to step into the Agents SDK’s loop.

**Read one run’s logs locally.** Every line is JSON on the terminal. Save and filter them (needs `jq`, `brew install jq`):

```bash
uv run python -m backend.local_server 2>&1 | tee /tmp/pm.log
grep '"run_id": "r-PASTE"' /tmp/pm.log | jq -c '{time, component, span, message, duration_ms, outcome, error_type}'
```

The run ID is in the Run now response in the browser’s Network tab, and on every line of `GET /api/runs`.

**Run the Researcher alone.** With the local server running (it owns the in-memory AWS), save this outside the repo, for example `~/pm-debug/research_once.py`, and run `PYTHONPATH=. uv run python ~/pm-debug/research_once.py user_YOURID "Latest news on NVDA"` from the repo root. Your Clerk user ID (`user_…`) is in the Clerk dashboard under Users.

```python
import asyncio, sys
from backend.local_server import _prepare
_prepare()  # the local server's settings: LOCAL_MODE, moto on :5005, your Bedrock profile

from backend.agents.common import setup_tracing
from backend.agents.researcher import research
from backend.shared.db import Repository
from backend.shared.memory_store import MemoryStore
from backend.shared.models import ResearchRequest

repo = Repository()
setup_tracing(repo)
req = ResearchRequest(user_id=sys.argv[1], run_id="r-debug-research",
                      request=sys.argv[2] if len(sys.argv) > 2 else "Latest news on NVDA and AMD.",
                      model="openai.gpt-6-luna")
print(asyncio.run(research(req, repo, MemoryStore(repo))).model_dump_json(indent=2))
```

**Run the Trader alone**, reusing the brief of an earlier run (pass your user ID and that run’s ID). Trades land in your local account, so the page shows them. Run it the same way: `PYTHONPATH=. uv run python ~/pm-debug/trade_once.py user_YOURID r-RUNID`.

```python
import asyncio, sys, time
from backend.local_server import _prepare
_prepare()

from backend.agents.common import setup_tracing
from backend.agents.researcher import research
from backend.agents.trader import run_trader
from backend.shared import invoke
from backend.shared.config import get_settings
from backend.shared.db import Repository
from backend.shared.memory_store import MemoryStore
from backend.shared.models import ResearchBrief, ResearchRequest, TraderRequest

user_id, run_id = sys.argv[1], sys.argv[2]
repo = Repository()
setup_tracing(repo)
# the Trader's follow-up research runs in this process too
invoke.register_local(get_settings().researcher_function, lambda e: asyncio.run(
    research(ResearchRequest.model_validate(e), repo, MemoryStore(repo))).model_dump(mode="json"))
brief = ResearchBrief.model_validate(repo.get_run(user_id, run_id)["brief"])
req = TraderRequest(user_id=user_id, run_id=f"{run_id}-retrade", mode="trade",
                    model="openai.gpt-6-luna", researcher_model="openai.gpt-6-luna",
                    brief=brief, deadline_epoch=time.time() + 480)
print(asyncio.run(run_trader(req, repo)).model_dump_json(indent=2))
```

Both scripts were checked against `main` with mocked models. **The Planner alone**, with the Researcher and Trader stubbed, is what `backend/tests/test_planner.py` does: `uv run pytest backend/tests/test_planner.py -q`, or run one test under the “Backend: tests” launch config.

## Debugging on AWS

Every line the code writes is one JSON object, and every line written during a run carries `run_id`, so one Logs Insights query over the four Lambda log groups shows the whole run in order.

**Log groups** (stack `portfolio-manager-backend`, region us-east-1)

| Log group | What it holds |
| --- | --- |
| `/aws/lambda/portfolio-manager-backend-api` | The `request` access line per call, `sign-in rejected`, `rate limit reached`, and for Run now the `agent start` span with the run ID |
| `/aws/lambda/portfolio-manager-backend-planner` | `run`, `choose focus` and `agent call` spans, `run finished` with the final status |
| `/aws/lambda/portfolio-manager-backend-researcher` | `research` span, `tool server started`, model and tool lines (`agent generation`, `agent function`, `agent mcp_tools`) |
| `/aws/lambda/portfolio-manager-backend-trader` | `trade` and `follow-up research` spans, model and tool lines |
| API Gateway access log (logical ID `ApiAccessLogs` in the backend stack; the name is generated) | One line per request, with `status` and `authError`, including 401s and 429s that never reached the Lambda |

**The whole run, in order.** In CloudWatch, Logs Insights, select the four Lambda log groups:

```
fields @timestamp, @log, component, span, message, duration_ms, outcome, kind, error_type, error
| filter run_id = "r-PASTE"
| sort @timestamp asc
| limit 500
```

Read it top to bottom: each step has a `started` and a `finished` (or `failed`) line, and `parent_span_id` points to the step that called it (the Researcher’s `research` span points to the Planner’s `agent call`, a follow-up to the Trader’s `follow-up research`). The first `failed` line or `outcome` other than `ok` is where it broke; it has the traceback.

**Recent runs that didn’t succeed** (planner log group):

```
fields @timestamp, run_id, trigger, status, duration_s, tokens
| filter message = "run finished" and status != "succeeded"
| sort @timestamp desc
| limit 20
```

**Slowest steps of a run:** same log groups, `filter run_id = "r-PASTE" and ispresent(duration_ms) | sort duration_ms desc | limit 20`. Model calls show as `agent generation` lines with `agent_model` and `tokens`.

**Lambda timeouts and crashes** are written by AWS without `run_id`. Take `lambda_request_id` from any line of that run, then query `filter @requestId = "PASTE"` in that function’s log group to see the `Task timed out` or out-of-memory `REPORT` line. Users appear in logs only as `user`, the first 12 hex characters of the SHA-256 of their Clerk ID.

**Failure signatures**

| What you see | Where it shows | Likely cause |
| --- | --- | --- |
| Red “Sign in required” | API log `sign-in rejected` with a reason, or `authError` in the access log | Token template, audience or `CLERK_AUTHORIZED_PARTIES` doesn’t match the site |
| 429 “Rate limit reached” or “Daily limit of 24…” | API log `rate limit reached` with `limit` | 6 Run nows an hour, or 24 runs a day |
| 409 “A run is already in progress” with nothing running | Latest run record still `queued` or `running` | A stuck run (last two rows) |
| 503 “Could not start the run” | API log `agent start failed` with `kind` | Wrong Planner name, missing invoke permission, or `throttled` |
| Status `skipped_market_closed` | Planner `run skipped` | Massive key set and the exchange is closed |
| `research_failed`, `tool_server_error` | Researcher `tool server ... did not start` | Tavily key missing in Parameter Store, or Node packages missing from the image |
| `research_failed`, `timeout` | Researcher `research timed out after 170 s` | Slow search or model; check the slowest steps |
| `model_auth`, “Bedrock AccessDeniedException” | `agent generation error` | IAM `BedrockModels` statement doesn’t list the model, or model access isn’t enabled |
| `model_rate_limited` | Same | Bedrock `ThrottlingException`; no retries by design |
| `max_turns` | Agent span failed | The agent needed more than 20 turns |
| `failed`, “trade step: … timeout” | Planner `agent call failed` with `kind=timeout` | The Trader ran past its wait; look for `trader timed out` in the trader log |
| `failed`, `function_error` | Planner `agent call failed`; traceback in the target’s log group | The Researcher or Trader Lambda crashed or ran out of memory |
| Run stuck `queued` | No planner lines for the run; check the `agent start` line and the dead-letter queue | The Planner never started, or crashed before it saved `running` |
| Run stuck `running` | Planner `Task timed out after 900.00 seconds` | The Planner hit its hard limit, so its `finally` never saved a status |

Nothing resets a stuck run today: the button stays disabled and Run now answers 409 until that run’s `status` in the runs table is changed (for example to `failed`). The run lock itself expires after 15 minutes. When `OPENAI_API_KEY` is set, the same run also shows on the OpenAI Traces page, grouped by the run ID.

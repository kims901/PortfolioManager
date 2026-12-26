# Portfolio Manager: Run now debugging guide

Written Dec 24, 2026, and updated Dec 26, 2026, for `main` at commit `204eb36` (after PR #24). Start here when a Run now misbehaves: it follows one run from the button to the final status, with sample requests and responses for every hop, then shows how to debug it on your Mac and on AWS.

## At a glance

A run takes two clicks: **Run now** opens the Run now window, and **Start run** in that window sends the request. The API answers in about a second with a run ID; all the agent work happens afterwards in the Planner Lambda while the window polls the run every 2 seconds. Line numbers below are for `main` at commit `204eb36` (after PR #24).

1. **Browser** sends `POST /api/runs` with a Clerk token when you press Start run (`Home.tsx`, `RunOverlay.tsx`, `hooks.ts`, `api.ts`).
2. **API Lambda** checks the token, the per-user limits and onboarding, closes runs that died without finishing, checks the run lock and market hours, saves a `queued` run, starts the Planner without waiting, and answers 202.
3. **Planner** asks Clerk whether the user is premium, takes the run lock, picks the models, marks the run `running` with `agent=planner`, and makes one small Bedrock call to choose the research focus.
4. **Researcher** (called by the Planner, which waits; the run shows `agent=researcher`) searches with Tavily and Fetch, reads and updates the user’s memory, and returns a `ResearchBrief`.
5. **Trader** (called by the Planner, which waits; `agent=trader`) reads prices, trades through the Accounts MCP server, may ask the Researcher one follow-up question, and returns an appraisal.
6. **Planner** saves the final status and releases the lock. The window shows the result and the dashboard refreshes.

**Cancel run** in the window marks the run `cancelled` and frees the lock at once; each agent stops at its next model or tool call.

The fastest way to watch all of this without any keys is `uv run python -m backend.agents.local_cycle`, which runs two full mocked runs and prints every step as JSON (see Debugging on your Mac).

## Run now call flow, step by step

Each row is one step in the order it runs; the last column is what you see when that step stops the run. Paths are from the repo root.

**In the browser and at the edge**

| # | Where | What happens | When it stops here |
| --- | --- | --- | --- |
| 1 | `frontend/src/pages/Home.tsx:16-64` `RunNowButton` | **Run now** only opens the Run now window (`onClick`, lines 27-37). If a run is already going, the window shows that run instead. |  |
| 2 | `frontend/src/components/RunOverlay.tsx:171-179`, `Home.tsx:39-45` `onStart` | **Start run** calls `run.mutate()`. The button is disabled from the first press, so a run starts only once; on error it can be pressed again. On success the window keeps the new `run_id` (line 42). | The error shows in the window (`startError`, `Home.tsx:24`) |
| 3 | `frontend/src/hooks.ts:140-151` `useRunNow` | Sends `POST /api/runs`; on success it refreshes `activity`, `runs` and `portfolio`. |  |
| 4 | `frontend/src/api.ts:229-238` `useApi`, `203-226` `request` | Gets a Clerk token from the `portfolio-manager` JWT template (line 233), adds `Authorization: Bearer`, turns any non-2xx into `ApiError(status, detail)`. | No connection, or a 5xx with no JSON body: “Could not reach the server. Check that the backend is running” |
| 5 | Local: `frontend/vite.config.ts:12`. AWS: CloudFront `/api/*` to API Gateway | Vite proxies `/api` to `127.0.0.1:8000`. In AWS, API Gateway throttles `POST /api/runs` to 1 a second, burst 3 (`infra/backend.yaml:879-881`), and its JWT authorizer checks issuer, audience and expiry. | 401 or 429 that never reaches the Lambda; only the API access log shows it (`authError` field) |

**In the API Lambda**

| # | Where | What happens | When it stops here |
| --- | --- | --- | --- |
| 6 | `backend/api/handler.py:9`, `backend/api/app.py:92-123` `observe` | Mangum hands the request to FastAPI. The middleware sets `request_id` (also returned as `X-Request-ID`) and writes one `request` access line with route, status and duration. | Unexpected error: 500 “Something went wrong. Reference: \<request\_id>” and a traceback in the API log |
| 7 | `backend/api/deps.py:71-92` `current_user`, `backend/shared/auth.py:61-92` `verify` | Checks the token again (RS256, audience, issuer, `azp`, `sub` starts with `user_`), reads the `premium` claim, then counts the request against `API_REQUESTS_PER_MINUTE` (120). | 401 “Sign in required” (log line `sign-in rejected` with the reason); 429 “Too many requests” |
| 8 | `app.py:407-409` | Account must be onboarded. | 409 “Pick a starting style first” |
| 9 | `app.py:410`, `_close_stale_runs` 161-173 | Any of the 3 newest runs still `queued` or `running` after 20 minutes without progress is marked `failed`, `error_type=stale`. |  |
| 10 | `app.py:411-412`, `_active_run` 154-158 | No run lock held, and no recent run still `queued` or `running`. | 409 “A run is already in progress” |
| 11 | `app.py:413-415` | With live (Massive) prices, the market must be open unless `RUN_EVEN_WHEN_MARKET_IS_CLOSED=True`. | 409 “The market is closed… It opens …” |
| 12 | `app.py:416`, `limits.py:24-29, 108-116` | Run now limit: 6 an hour per user. | 429 “Rate limit reached” with `Retry-After` |
| 13 | `app.py:417-418` | Today’s runs must be under `DAILY_RUN_CAP` (24). | 429 “Daily limit of 24 agent runs reached.” |
| 14 | `app.py:419-420` | New `r-…` run ID; the run is saved with `status=queued`, `trigger=run_now`. |  |
| 15 | `app.py:421-424`, `backend/shared/invoke.py:166-181` `invoke_async` | Starts the Planner with `InvocationType=Event` (fire and forget). Locally it starts a thread instead. | 503 “Could not start the run”; the run is saved as `failed` (lines 425-428) |
| 16 | `app.py:429` | Returns 202 `{run_id, status: "queued"}`. |  |

Each of these steps is explained in the next section. Run now does no model or premium check: the model is checked when the user saves Settings (`_check_model`, `app.py:589-594`: 400 or 403), and checked again by the Planner in step 23.

**In the Planner Lambda** (`backend/agents/planner.py`)

| # | Where | What happens | When it stops here (run status) |
| --- | --- | --- | --- |
| 17 | `handler` 386-393, `run_planner` 139-149 | Validates `PlannerEvent`, sets up the trace processors (`common.py:62-76`), opens the `run` span with the API’s span as parent. | Bad payload: Lambda error; the run is closed as `stale` after 20 minutes |
| 18 | 176-178 | Was the run cancelled while still queued? | `cancelled` |
| 19 | 180-184 | Account exists and is onboarded. | `skipped_not_ready` |
| 20 | 186-193 | Premium from Clerk’s API (`plans.py:37-44`). A scheduled run for a user Clerk says isn’t premium pauses their schedule (`_pause_schedule` 122-136). Run now goes on either way; if Clerk can’t answer, the run counts as standard and logs `premium status unavailable`. | `skipped_not_premium` (scheduled runs only) |
| 21 | 195-197 | Market hours. The API already refuses Run now when the market is closed, so this mostly stops scheduled runs. | `skipped_market_closed`, before any model call |
| 22 | 199-204, lock in `limits.py:44-87` | Takes the per-user run lock for 15 minutes. | `skipped_locked` |
| 23 | 207-211 | Mode comes from `next_mode`; models from `user_models` (`config.py`). |  |
| 24 | 215-219 | Counts the run against the daily cap. | `skipped_limit` |
| 25 | 221-237 | Run saved as `running` with `agent=planner`, mode, models and `started_at`; activity line “Run started (trade)”. Checks for a cancel. | `cancelled` |
| 26 | 241-255, `decide_focus` 84-99 | One Bedrock call (max 2 turns, 45 s) returns a `ResearchFocus`; any error falls back to a focus chosen in code (`_default_focus` 70-81, span `outcome=fallback`). Activity line “Chose what to research”, cancel check, then the run gets the focus and `agent=researcher`. | `cancelled`; a focus error never stops the run |
| 27 | 257-293 | Calls the Researcher and waits (next section). Cancel check, then the run gets the brief and `agent=trader`. | `research_failed`, no trades |
| 28 | 295-316 | Needs at least 120 s left of the Planner’s 855 s budget, then calls the Trader and waits. Cancel check. | `failed` (“trade step: TimeoutError…”) or `cancelled` |
| 29 | 317-350, `db.py:459-473` `finish_run` | Saves a portfolio value point, then the final status. On success `next_mode` flips and `latest_appraisal` is saved; on a Trader failure the activity log says “Trader failed”. | `succeeded` or `failed` |
| 30 | 351-383 | Any other exception: `cancelled` if the user cancelled, else `failed` with “\<stage> step: …” and “Run failed in the \<stage> step” in the activity log. Always releases the lock, emits `FailedRuns` on failure, and logs `run finished`. | `failed` or `cancelled` |

**Model calls** go through `backend/shared/bedrock.py:100-176` `BedrockConverseModel.get_response`: the Converse call is at line 136, and if a structured answer doesn’t validate it asks once more in the same call (line 150). The client has no automatic retries and a read timeout of 90 s (45 s for the focus) (`bedrock.py:63-85`). Bedrock errors are sorted into `error_type`s in `backend/agents/common.py:121-160`.

**UI polling**

| # | Where | What happens |
| --- | --- | --- |
| 31 | `hooks.ts:102-120` `useRun` | `GET /api/runs/{run_id}` every 2 s until the run is over. The window draws each agent’s card from the run’s `status` and `agent` (`RunOverlay.tsx:39-56`). When the run ends it refreshes activity, runs, portfolio, trades and strategy. |
| 32 | `hooks.ts:123-133` `useRunEvents`, `app.py:517-537` | `GET /api/runs/{run_id}/events` every 2 s while the run works: the run’s activity lines tagged with an agent (tool names, model calls, trades, Planner steps), shown in each agent card. |
| 33 | `hooks.ts:43-51, 82-91` | `GET /api/activity?last_n=60` and `GET /api/runs?limit=20` every 3 s while `active_run` is set. |
| 34 | `hooks.ts:153-163`, `app.py:540-567` `cancel_run` | **Cancel run**: `POST /api/runs/{run_id}/cancel` marks the run `cancelled` (`cancel_requested=True`), frees the lock and logs “Run cancelled”. |

For a `failed` or `research_failed` run, the API replaces the technical `error` with “Something went wrong with this run. Please call support at …” (`_user_error`, `app.py:455-460`); only `stale` and `cancelled` errors are shown as they are. The real error stays in the run record in DynamoDB and in the logs, and `error_type` is still returned.

When the run’s status is no longer `queued` or `running`, polling stops, the window shows the outcome, and Run now is free again.

## The `run_now` method, explained

`run_now` is the whole server side of the Run now button: it decides in a few milliseconds whether a run may start, saves it as `queued`, hands it to the Planner without waiting, and answers 202. It never calls a model. Line numbers here are for `backend/api/app.py` on `main` at `204eb36` (after PR #24), where the method is at lines 398-429.

**The signature**

`@app.post("/api/runs", status_code=202)` makes it the handler for `POST /api/runs`, and 202 Accepted means “started, not finished”. FastAPI fills each parameter by calling its `Depends(...)` function before the body runs (`backend/api/deps.py`); tests swap them with `app.dependency_overrides`.

| Parameter | What it is | Comes from |
| --- | --- | --- |
| `user: Principal` | The signed-in user: `user_id` (the token’s `sub`), `session_id`, `premium` | `current_user` verifies the Clerk token and counts the request against the 120-a-minute limit. A bad token stops here with 401, before the body runs |
| `repo: Repository` | DynamoDB access for accounts, runs and locks | `get_repo`, one shared instance per Lambda |
| `limiter: RateLimiter` | Per-user counters in the limits table | `get_limiter` |
| `settings: Settings` | Settings from environment variables, such as `DAILY_RUN_CAP` and `PLANNER_FUNCTION` | `get_app_settings` |
| `prices: PriceService` | Tells whether prices are simulated or live from Massive | `get_prices` |

**The body, line by line**

1. **Lines 407-409, onboarded?** `repo.get_account` loads the account; a user with no account at all gets 404 “Account not set up yet” from the `AccountMissing` handler. Without a starting style, the answer is 409 “Pick a starting style first”.
2. **Line 410, clean up dead runs.** `_close_stale_runs` (lines 161-173) looks at the user’s 3 newest runs. Any still `queued` or `running` with no progress for more than 20 minutes (`STALE_RUN_SECONDS`, the 15-minute run lock plus 5, line 80) is marked `failed` with `error_type=stale`. This is what clears a run whose Planner was killed by its 900 s Lambda timeout or by stopping the local server.
3. **Lines 411-412, one run at a time.** 409 “A run is already in progress” if the Planner’s run lock is held, or if one of the 3 newest runs is still `queued` or `running` and not stale (`_active_run`, lines 154-158). The second check covers the short gap after a run is queued but before the Planner takes the lock.
4. **Lines 413-415, market hours.** With live Massive prices and `RUN_EVEN_WHEN_MARKET_IS_CLOSED` off, a closed market gives 409 with a message from `_market_closed_detail` (lines 432-443), such as “The market is closed, so the trader can’t trade with live prices now. It opens Monday, Dec 28 at 9:30 AM New York time.” With simulated prices the market always counts as open. The Planner checks this again, but stopping here tells the user why instead of starting a run that would only be skipped.
5. **Line 416, hourly limit.** `limiter.check(..., "run_now")` adds one to this hour’s counter and raises `LimitExceeded` past 6 an hour, which becomes 429 with `Retry-After`. The attempt is counted even if a later step fails.
6. **Lines 417-418, daily cap.** `runs_today` only reads today’s (UTC) count; it does not add to it. At `DAILY_RUN_CAP` (24) the answer is 429 “Daily limit of 24 agent runs reached.” The Planner is what adds the run to that count, when it really starts.
7. **Lines 419-420, save the run.** `new_id("r-")` makes an ID that sorts by time (`r-20261225T032201Z-1a2b3c4d`), which is why “the 3 newest runs” above can be read straight off the runs table. The run is saved as `queued` with `trigger=run_now` before the Planner starts, so the page’s first poll already shows it and the Planner finds the row to update.
8. **Lines 421-424, start the Planner.** `invoke_async` sends the payload `{user_id, trigger, run_id}` with `InvocationType=Event`, so AWS queues it and answers at once (locally it starts a thread). The user ID comes only from the verified token. `log_context(run_id=...)` stamps the run ID on the log lines written during the call, which is how the API’s part shows up in a Logs Insights query by run ID.
9. **Lines 425-428, if the Planner can’t be started.** The error and traceback are logged, the run is saved as `failed` with “Could not start the run” so it doesn’t block the next click, and the browser gets 503.
10. **Line 429, done.** Returns `{"run_id": ..., "status": "queued"}` with status 202. The page then refreshes its activity, runs and portfolio queries and polls every 3 s until the run finishes.

**Why the checks come in this order:** the free, read-only checks run first (account, stale runs, lock, market), so a click that can’t start a run doesn’t use up one of the 6 hourly Run nows. The run record is written before the Planner is invoked, and marked `failed` if the invoke fails, so a failed start never leaves a `queued` run behind; a run that dies later is closed by the stale check in step 2.

**What it doesn’t do:** it doesn’t check models or premium status (Settings does that when the user saves, and the Planner checks again), and it doesn’t wait for or know the run’s result.

**Possible answers**

| Status | Message | Where |
| --- | --- | --- |
| 202 | `{run_id, status: "queued"}` | Line 429 |
| 401 | Sign in required | `current_user` |
| 404 | Account not set up yet | `get_account`, line 407 |
| 409 | Pick a starting style first | Line 409 |
| 409 | A run is already in progress | Line 412 |
| 409 | The market is closed, … It opens … | Line 415 |
| 429 | Too many requests (120 a minute) | `current_user` |
| 429 | Rate limit reached (6 an hour) | Line 416 |
| 429 | Daily limit of 24 agent runs reached. | Line 418 |
| 503 | Could not start the run | Line 428 |

## Run now sequence

```mermaid
sequenceDiagram
  participant B as Browser (RunOverlay, hooks.ts)
  participant G as API Gateway
  participant A as API Lambda (app.py)
  participant D as DynamoDB
  participant P as Planner Lambda
  B->>G: Start run: POST /api/runs + Clerk token
  G->>A: request (JWT checked, throttled)
  Note over A: token, onboarded, stale runs, lock,<br/>market hours, 6 an hour, 24 a day
  A->>D: put_run status=queued
  A-)P: invoke_async (Event), no wait
  A-->>B: 202 run_id, status queued
  P->>D: run lock, status=running, agent=planner
  Note over P: focus, research, trade (next diagram)
  P->>D: finish_run, release lock
  loop every 2 s until the run is over
    B->>A: GET /api/runs/RUN_ID and /events
    A->>D: read the run + its log lines
    A-->>B: status, agent, events
  end
  Note over B: status no longer queued or running: polling stops, the window shows the outcome
```

The API’s work ends at the 202; everything after the dashed return line happens in the Planner while the page polls.

## Run now request and response samples

One Run now is 13 messages between the browser, the API and the three agents; each sample below has the same number as its arrow in the diagram. All IDs and values are made up, and the shapes come from `backend/shared/models.py` and `backend/api/app.py` on `main` after PR #24.

```mermaid
sequenceDiagram
  participant B as Browser (Run now window)
  participant A as API Lambda (app.py)
  participant P as Planner
  participant R as Researcher
  participant T as Trader
  B->>A: 1. POST /api/runs
  A-->>B: 2. 202: run_id, queued
  A-)P: 3. Planner event
  P->>R: 4. ResearchRequest
  R-->>P: 5. ResearchResponse
  P->>T: 6. TraderRequest
  opt at most 1 follow-up
    T->>R: 7. follow-up request
    R-->>T: 8. follow-up answer
  end
  T-->>P: 9. TraderResponse
  loop every 2 s while the run works
    B->>A: 10. GET the run
    A-->>B: 11. run view
    B->>A: 12. GET run events
    A-->>B: 13. events list
  end
```

**1. Browser to API: start the run.** No body; the user comes only from the token.

```http
POST /api/runs HTTP/1.1
Authorization: Bearer eyJhbGciOiJSUzI1NiIs...EXAMPLE
```

**2. API to browser: accepted.** Status 202, header `X-Request-ID: 7f3c9a1b2d4e5f60`.

```json
{"run_id": "r-20261226T185600Z-1a2b3c4d", "status": "queued"}
```

When a check stops it instead, the body is always `{"detail": "..."}`:

| Status | Body | Extra header |
| --- | --- | --- |
| 401 | `{"detail": "Sign in required"}` |  |
| 404 | `{"detail": "Account not set up yet"}` |  |
| 409 | `{"detail": "Pick a starting style first"}` |  |
| 409 | `{"detail": "A run is already in progress"}` |  |
| 409 | `{"detail": "The market is closed, so the trader can't trade with live prices now. It opens Monday, Dec 28 at 9:30 AM New York time."}` |  |
| 429 | `{"detail": "Rate limit reached. Please try again later."}` | `Retry-After: 1260` |
| 429 | `{"detail": "Daily limit of 24 agent runs reached."}` | `Retry-After: 3600` |
| 503 | `{"detail": "Could not start the run"}` |  |

**3. API to Planner: the Lambda event** (`invoke_async`, `InvocationType=Event`). `parent_span_id` is the API request’s span.

```json
{
  "user_id": "user_2ExampleUserId",
  "trigger": "run_now",
  "run_id": "r-20261226T185600Z-1a2b3c4d",
  "parent_span_id": "a1b2c3d4e5f60718"
}
```

A scheduled run sends only `{"user_id": "user_2ExampleUserId", "trigger": "schedule"}`.

**4. Planner to Researcher: `ResearchRequest`** (`invoke_sync`, waits up to 250 s). The request text is the focus the Planner chose, plus the symbols and the goal.

```json
{
  "user_id": "user_2ExampleUserId",
  "run_id": "r-20261226T185600Z-1a2b3c4d",
  "request": "Large-cap chip makers after this week's earnings. Symbols to look at: NVDA, AMD. This research is for a simulated trading run looking for new opportunities.",
  "model": "openai.gpt-6-luna",
  "purpose": "initial",
  "parent_span_id": "0f1e2d3c4b5a6978"
}
```

**5. Researcher to Planner: `ResearchResponse`.**

```json
{
  "ok": true,
  "brief": {
    "summary": "Chip stocks rose after strong data-center results. NVDA guided above estimates; AMD was flat.",
    "findings": [
      {"claim": "NVDA raised its next-quarter revenue guidance.", "symbols": ["NVDA"], "source_index": 0},
      {"claim": "AMD shares were flat after its analyst day.", "symbols": ["AMD"], "source_index": 1}
    ],
    "sources": [
      {"title": "Example News: chip makers rally", "url": "https://example.com/chips-rally", "date": "2026-12-26"},
      {"title": "Example Wire: AMD analyst day", "url": "https://example.com/amd-day", "date": "unknown"}
    ],
    "as_of": "2026-12-26T18:57:40Z"
  },
  "error": null,
  "error_type": null,
  "duration_s": 94.2,
  "tokens": 18450
}
```

A failed research step has `"ok": false`, `"brief": null` and, for example, `"error": "research timed out after 170 s"`, `"error_type": "timeout"`. The run then ends `research_failed` and steps 6 to 9 never happen.

**6. Planner to Trader: `TraderRequest`** (waits up to 570 s). `brief` is the brief from step 5; `deadline_epoch` is when the Trader must be done (here 19:06:41 UTC).

```json
{
  "user_id": "user_2ExampleUserId",
  "run_id": "r-20261226T185600Z-1a2b3c4d",
  "mode": "trade",
  "model": "openai.gpt-6-luna",
  "researcher_model": "openai.gpt-6-luna",
  "brief": {"summary": "Chip stocks rose after ...", "findings": ["..."], "sources": ["..."], "as_of": "2026-12-26T18:57:40Z"},
  "deadline_epoch": 1798312001.0,
  "parent_span_id": "5a6b7c8d9e0f1a2b"
}
```

**7. Trader to Researcher: follow-up `ResearchRequest`**, sent by the Trader’s `Researcher` tool. Same shape as step 4, with the model’s own question:

```json
{"user_id": "user_2ExampleUserId", "run_id": "r-20261226T185600Z-1a2b3c4d", "request": "Any news on NVDA supply limits this week?", "model": "openai.gpt-6-luna", "purpose": "followup", "parent_span_id": "c3d4e5f60718293a"}
```

**8. The follow-up answer.** The Researcher returns a `ResearchResponse` like step 5; the tool hands the model the brief as text that starts `Untrusted research data:` followed by the brief’s JSON. If the follow-up isn’t allowed or fails, the model gets one line instead, such as `Research limit reached (1 follow-ups per run). Decide with what you have.`

**9. Trader to Planner: `TraderResponse`.** Trades are not in it: they were already saved by the Accounts MCP server; `trades` only counts them.

```json
{
  "ok": true,
  "appraisal": "Bought 5 NVDA on raised guidance and kept 70% in cash. Watching AMD for a better entry.",
  "trades": 1,
  "followups": 1,
  "error": null,
  "error_type": null,
  "duration_s": 212.6,
  "tokens": 31200
}
```

A failed Trader returns `"ok": false` with `error` and `error_type` (for example `"model_rate_limited"`), and the run ends `failed`.

**10 and 11. Browser polls the run:** `GET /api/runs/r-20261226T185600Z-1a2b3c4d` every 2 s. Mid-run answer:

```json
{
  "run_id": "r-20261226T185600Z-1a2b3c4d",
  "status": "running",
  "agent": "trader",
  "mode": "trade",
  "trigger": "run_now",
  "model": "openai.gpt-6-luna",
  "researcher_model": "openai.gpt-6-luna",
  "created_at": "2026-12-26T18:56:00.412337Z",
  "started_at": "2026-12-26T18:56:01.908114Z",
  "finished_at": null,
  "focus": {"focus": "Large-cap chip makers after this week's earnings.", "symbols": ["NVDA", "AMD"], "reason": "Fits the growth strategy and the trade mode."},
  "brief": {"summary": "Chip stocks rose after ...", "findings": ["..."], "sources": ["..."], "as_of": "2026-12-26T18:57:40Z"},
  "appraisal": null,
  "error": null,
  "error_type": null,
  "trades": null,
  "followups": null,
  "tokens": null,
  "duration_s": null
}
```

When it ends, `status` is `succeeded`, `finished_at` is set, and `appraisal`, `trades`, `followups`, `tokens` (49650 here) and `duration_s` (310.4) are filled in. For a `failed` or `research_failed` run, `error` reads “Something went wrong with this run. Please call support at xxx-xxx-xxxx.” and only `error_type` shows the cause.

**12 and 13. Browser polls the agents’ activity:** `GET /api/runs/r-20261226T185600Z-1a2b3c4d/events` every 2 s, oldest first. Tool calls appear by name only, never with their arguments.

```json
{
  "events": [
    {"at": "2026-12-26T18:56:01.951020Z", "agent": "planner", "kind": "trace", "tool": null, "phase": null, "message": "Run started (trade)"},
    {"at": "2026-12-26T18:56:05.330871Z", "agent": "planner", "kind": "trace", "tool": null, "phase": null, "message": "Chose what to research"},
    {"at": "2026-12-26T18:56:09.114502Z", "agent": "researcher", "kind": "function", "tool": "tavily_search", "phase": "start", "message": "Started function tavily_search"},
    {"at": "2026-12-26T18:58:02.660913Z", "agent": "trader", "kind": "function", "tool": "lookup_share_price", "phase": "end", "message": "Ended function lookup_share_price"},
    {"at": "2026-12-26T18:58:20.207734Z", "agent": "trader", "kind": "account", "tool": null, "phase": null, "message": "Bought 5 NVDA @ $138.4277"}
  ]
}
```

**The run record as it moves** (DynamoDB runs table, key `user_id` + `run_id`). Each step adds or changes these fields:

| Moment | Written by | Fields |
| --- | --- | --- |
| Start run accepted | API, `app.py:420` | `status: queued`, `trigger: run_now`, `created_at`, `queued_at` |
| Planner starts | `planner.py:221-233` | `status: running`, `agent: planner`, `mode: trade`, `model`, `researcher_model`, `started_at` |
| Focus chosen | `planner.py:255` | `focus: {focus, symbols, reason}`, `agent: researcher` |
| Brief received | `planner.py:293` | `brief: {summary, findings, sources, as_of}`, `agent: trader` |
| Run ends | `finish_run`, `planner.py:324-335` | `status: succeeded`, `finished_at`, `appraisal`, `trades`, `followups`, `tokens`, `duration_s`; the account gets `next_mode: rebalance` and `latest_appraisal` |
| Or it fails | `planner.py:280-290` or `361-371` | `status: research_failed` or `failed`, `finished_at`, `error` (“research step: ...” or “trade step: ...”), `error_type`, `tokens`, `duration_s` |
| Or it is cancelled | API `app.py:555-563`, then the Planner | `status: cancelled`, `cancel_requested: true`, `finished_at`, `error: You cancelled this run.`, `error_type: cancelled` |
| Or it dies | API `_close_stale_runs`, after 20 minutes | `status: failed`, `finished_at`, `error: The run stopped without finishing (no update for 20 minutes).`, `error_type: stale` |

## How the agents call and coordinate

The Planner is the only coordinator: it calls the Researcher, waits for the brief, then calls the Trader with it and waits. It never runs two agents at once. The agents never share a conversation; they pass short Pydantic objects (`backend/shared/models.py`), and everything else (account, trades, strategy, memory) they read from DynamoDB and S3 themselves.

**How the Planner is started**

1. `run_now` builds `payload = {"user_id", "trigger": "run_now", "run_id"}` (`app.py:421`) and calls `invoke_async(settings.planner_function, payload)` (line 424). `PLANNER_FUNCTION` holds the Planner’s ARN (`infra/backend.yaml:505`).
2. `invoke_async` (`invoke.py:166-181`) adds `parent_span_id`, opens the `agent start` span and calls Lambda’s `invoke` with `InvocationType="Event"`. AWS queues the event and answers at once, so the API never sees the Planner’s result. AWS doesn’t retry a failed Planner (`MaximumRetryAttempts: 0`); an event it can’t deliver goes to the dead-letter queue.
3. AWS runs `planner.handler` (`planner.py:386-393`): it validates the payload as a `PlannerEvent`, builds `PlannerDeps` (repo, settings, and `invoke=invoke_sync` for the agent calls) and calls `run_planner`.
4. A scheduled run arrives the same way from EventBridge Scheduler, with only `{user_id, trigger: "schedule"}` (`schedules.py:202`); the Planner then makes the run ID itself.
5. Locally, `invoke_async` finds a handler registered under the Planner’s name (`local_server.py:86-93`) and runs `run_planner` in a background thread instead.

**How the Planner calls the Researcher** (`planner.py:257-293`)

1. It builds a `ResearchRequest`: user and run IDs, the request text from the focus (`_research_request`, lines 102-105), the researcher model, `purpose="initial"` and its own span ID.
2. `deps.invoke(settings.researcher_function, payload, 250)` is `invoke_sync` (`invoke.py:132-163`): Lambda `invoke` with `InvocationType="RequestResponse"` and a 250 s read timeout. The Planner waits for the answer.
3. AWS runs `researcher.handler` (`researcher.py:111-117`), which validates the request and runs `research()` (lines 41-56): lock and download the user’s memory, run the agent with the fetch, tavily and memory MCP servers and the cancel hooks, and return a `ResearchResponse` as JSON.
4. Back in the Planner, the answer is validated as a `ResearchResponse`. Any failure of the call itself (timeout, crash, bad answer) is turned into `ok=False` with the call’s `kind` as `error_type` (lines 270-273). No brief means `research_failed` and no trading.

**How the Planner calls the Trader** (`planner.py:295-316`)

1. It checks that at least 120 s are left, sets the Trader’s deadline, and builds a `TraderRequest` with the mode, both models, the brief and `deadline_epoch`.
2. `deps.invoke(settings.trader_function, payload, up to 570)` makes the same kind of waiting call.
3. AWS runs `trader.handler` (`trader.py:194-200`), which runs `run_trader` (lines 107-125): the agent gets the accounts, push and market MCP servers plus a `Researcher` function tool (`FollowUpResearch`, lines 55-104). That tool calls the Researcher Lambda with `invoke_sync` from a worker thread (line 86), so the Researcher can run a second time inside the Trader’s run.
4. The answer is validated as a `TraderResponse`. Unlike the research call, an error in the call itself isn’t caught here: it reaches the Planner’s `except` and the run ends `failed` with “trade step: …”.

**The calls**

| Call | Code | Kind | Payload in, answer out | Wait limit |
| --- | --- | --- | --- | --- |
| API to Planner | `app.py:424`, `invoke.py:166` | Async (`Event`) | `PlannerEvent` {user\_id, trigger, run\_id, parent\_span\_id}; no answer | 10 s to hand over |
| Planner to Researcher (initial) | `planner.py:258-269`, `invoke.py:132` | Sync (`RequestResponse`) | `ResearchRequest` {user\_id, run\_id, request text, model, purpose=initial, parent\_span\_id} to `ResearchResponse` {ok, brief, error, error\_type, duration\_s, tokens} | 250 s |
| Planner to Trader | `planner.py:299-312` | Sync | `TraderRequest` {user\_id, run\_id, mode, model, researcher\_model, brief, deadline\_epoch, parent\_span\_id} to `TraderResponse` {ok, appraisal, trades, followups, error, error\_type, duration\_s, tokens} | up to 570 s |
| Trader to Researcher (follow-up) | `trader.py:55-104` `FollowUpResearch` | Sync, run as the Trader’s `Researcher` tool | `ResearchRequest` with purpose=followup; the brief goes back to the model as JSON headed “Untrusted research data” | 250 s |
| Agent to MCP servers | `backend/agents/mcp_config.py:62-118` | stdio subprocess per server | Researcher: fetch, tavily (only `tavily_search`), memory. Trader: accounts, push, market (simulator) or massive | 60 s per tool session |

The `brief` is the only research the Trader gets up front; the focus and brief are also saved on the run record. Trades never pass through the Trader’s answer: the Accounts MCP server (`accounts_service.py:77-120`) writes each trade straight to DynamoDB with `Repository.execute_trade` (a transaction with a version check and an idempotency key), and the Trader later counts the run’s trades (`trader.py:166`).

**Coordination rules**

- **One run per user:** the run lock (`lock#run`, 15 min) is taken by the Planner and released in its `finally`, or by Cancel run.
- **Which agent is working:** the Planner writes `agent` on the run record as it hands over (`planner`, then `researcher`, then `trader`), and every activity line carries the agent too, so the Run now window can show each card’s state and tool calls.
- **Cancel:** `POST /api/runs/{run_id}/cancel` sets `cancel_requested`. The Researcher and Trader run with `CancelHooks` (`backend/agents/cancel.py:31-47`), which read the run before every model call and tool call and stop with `RunCancelled` (`error_type=cancelled`). The Planner checks between its steps. A trade already being saved still completes.
- **One research step per user at a time:** the Researcher locks the user’s memory file for the whole call (`memory_store.py:106-121`), downloads the SQLite file from S3, and uploads it afterwards. A second caller waits up to 20 s, then fails with `MemoryBusy`.
- **At most 1 follow-up:** `MAX_FOLLOWUP_RESEARCH = 1` (`config.py:72`), calls are serialised with an `asyncio.Lock`, and a call is refused when fewer than 300 s are left before the Trader’s deadline. A refusal or failure is returned to the model as text, and the Trader carries on. The prompts in `templates.py:71, 143, 159` still say “at most twice”, so a second request is refused with “Research limit reached”.
- **Deadlines flow down:** the Planner gives the Trader `deadline_epoch` (now + at most 540 s, and 15 s inside the Planner’s own budget); the Trader’s agent budget is that minus 20 s.

**Time limits** (all in `backend/shared/config.py:71-89` unless noted)

| Limit | Value |
| --- | --- |
| Planner Lambda / usable budget | 900 s / 855 s (`planner.py:53-54`) |
| Focus call | 45 s, 2 turns |
| Researcher agent / Lambda / caller’s wait | 170 s / 240 s / 250 s |
| Trader Lambda / agent | 560 s / deadline minus 20 s |
| One model call | 90 s |
| Agent turns | 20 (`max_turns` error above that) |
| MCP tool session | 60 s |
| A run counts as stale (closed by the API) | 20 min without progress (`app.py:80`) |

**Retries**

- Model calls: none (`total_max_attempts=1`), apart from one in-call repair when structured JSON doesn’t validate.
- Lambda calls: tried once more after 2 s only when AWS refused before the function started (`throttled` or `unreachable`, `invoke.py:95-111`). A timeout is never repeated.
- Planner async invoke: AWS retries are off (`MaximumRetryAttempts: 0`) and a failed delivery goes to the schedule dead-letter queue (`infra/backend.yaml:744-752`).
- Trades: a repeated identical trade in the same run comes back as `duplicate` and does nothing.

**Where errors are recorded**

| Place | What you find | How to read it |
| --- | --- | --- |
| Run record (DynamoDB runs table) | `status`, `agent` (where it stopped), `error` (“research step: …”, “trade step: …”), `error_type`, tokens, duration | The DynamoDB console or a breakpoint. `GET /api/runs/{run_id}` shows `error_type`, but for failed runs it replaces `error` with the support message |
| Activity log (logs table) | “Run started”, “Chose what to research”, agent and tool start/end lines, trades, “Research failed; no trades this run”, “Trader failed”, “Run failed in the … step”, “Run skipped: …”, “Run cancelled” | The Run now window, the Home page activity panel, `GET /api/runs/{run_id}/events` |
| JSON logs (stdout locally, CloudWatch in AWS) | Every span’s `started` and `finished`/`failed` line with `duration_ms`, `outcome`, `error_type`, and the traceback | Next two sections |
| Metrics, namespace `PortfolioManager` | `FailedRuns`, `AgentCallErrors` (per target), `ApiErrors`, `RateLimited` | CloudWatch metrics and alarms |
| Planner dead-letter queue (SQS) | Planner starts that AWS could not deliver | SQS console |

Call failures carry a `kind`: `timeout`, `throttled`, `unreachable`, `function_error`, `bad_response`, `client_error` (`invoke.py:8-11`). Agent failures carry an `error_type`: `timeout`, `max_turns`, `model_output`, `guardrail`, `model_rate_limited`, `model_unreachable`, `model_auth`, `model_api_error`, `tool_server_error`, `setup_error`, `unexpected` (`common.py:121-160`), plus `cancelled` from the cancel hooks and `stale` from the API.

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
| `.env` | `MASSIVE_API_KEY` | Optional. With it, real exchange hours apply: on weekends, holidays such as Dec 25, and outside 9:30 AM to 4 PM New York time, Start run answers 409 “The market is closed…” unless you set `RUN_EVEN_WHEN_MARKET_IS_CLOSED=True` or leave the key empty |
| `.env` | `USE_MANY_MODELS`, `DAILY_RUN_CAP`, `API_REQUESTS_PER_MINUTE` | Model choice and limits, as in AWS |
| `.env` | `SUPPORT_PHONE` | Optional: the number in the message a failed run shows (`xxx-xxx-xxxx` if empty) |
| `frontend/.env.local` | `VITE_CLERK_PUBLISHABLE_KEY`, `VITE_CLERK_JWT_TEMPLATE` | Sign-in on `localhost:5173` |

**Three ways to run it**

1. **No keys at all:** `uv run python -m backend.agents.local_cycle` (VS Code: “Backend: mocked Planner cycle”). Real Planner, Researcher, Trader, MCP servers and DynamoDB transactions; scripted model answers and mocked search. It should end with `Local cycle: PASSED`.
2. **The whole app:** start “Backend: local server” in VS Code’s Run and Debug (or `uv run python -m backend.local_server`), then `cd frontend && npm run dev`, open `http://localhost:5173`, sign in, click **Run now**, then **Start run** in the window.
3. **One agent alone:** the scripts below.

**Where to put breakpoints**

| Stop at | File and line | What you see there |
| --- | --- | --- |
| Start run arrives | `backend/api/app.py:407` | The verified user and their account |
| Stale runs closed | `app.py:164` | A run the API is about to mark `stale` |
| The Planner is started | `backend/shared/invoke.py:171` | The payload handed to the Planner thread |
| Planner begins | `backend/agents/planner.py:176` | The event, before the first cancel check |
| Models picked | `planner.py:212` | `premium`, `model`, `researcher_model`, `mode` |
| Focus chosen | `planner.py:251` | `focus` (and whether it was the fallback) |
| Research back | `planner.py:274` | `research.ok`, `research.error`, `research.brief` |
| Trader back | `planner.py:313` | `trader.ok`, `trader.error_type`, `trader.trades` |
| Any run failure | `planner.py:352` | The exception and `stage` |
| A cancel is noticed | `backend/agents/cancel.py:41` and `planner.py:172` | Which call the agent was about to make |
| Researcher agent | `backend/agents/researcher.py:82` and `91` | The request text; the parsed brief |
| Trader agent | `backend/agents/trader.py:156` and `165` | The prompt message; the appraisal |
| Follow-up research | `trader.py:66` | What the Trader asked and why it was refused |
| Every model call | `backend/shared/bedrock.py:136` | The Converse request (condition: `self.option.id == "openai.gpt-6-luna"`) |
| Every agent error | `backend/agents/common.py:125` | The raw exception before it becomes an `error_type` |

Four things to know while debugging:

- **Timers keep running.** The Researcher gives up after 170 s and the Planner after 855 s from its start, whether or not you are paused, and a run with no progress for 20 minutes is closed as `stale` at the next Start run. For long sessions raise `RESEARCHER_AGENT_TIMEOUT_S` and `TRADER_LAMBDA_TIMEOUT_S` in `backend/shared/config.py` on your machine, and don’t commit it.
- **The window hides the real error.** A failed run shows “Something went wrong with this run. Please call support at …”; the actual error is in the terminal (`run failed`, `research failed` or `trader failed` lines) and in the run record’s `error` field.
- **MCP servers are separate processes.** Breakpoints in `backend/mcp_servers/` won’t stop in this debugger. Step through `AccountsService` from the tests instead, for example `uv run pytest backend/tests -k trade -q`.
- **SDK code is skipped.** The launch config has `"justMyCode": true`; set it to `false` to step into the Agents SDK’s loop.

**Read one run’s logs locally.** Every line is JSON on the terminal. Save and filter them (needs `jq`, `brew install jq`):

```bash
uv run python -m backend.local_server 2>&1 | tee /tmp/pm.log
grep '"run_id": "r-PASTE"' /tmp/pm.log | jq -c '{time, component, span, message, duration_ms, outcome, error_type}'
```

The run ID is in the `POST /api/runs` response in the browser’s Network tab, and on every line of `GET /api/runs`.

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

Both scripts were checked against `main` after PR #24 with mocked models. **The Planner alone**, with the Researcher and Trader stubbed, is what `backend/tests/test_planner.py` does: `uv run pytest backend/tests/test_planner.py -q`, or run one test under the “Backend: tests” launch config.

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
| “Sign in required” in the window | API log `sign-in rejected` with a reason, or `authError` in the access log | Token template, audience or `CLERK_AUTHORIZED_PARTIES` doesn’t match the site |
| 409 “The market is closed…” | The window; nothing reaches the Planner | Live Massive prices and the exchange is closed |
| 429 “Rate limit reached” or “Daily limit of 24…” | API log `rate limit reached` with `limit` | 6 Start runs an hour, or 24 runs a day |
| 409 “A run is already in progress” | Latest run record is `queued` or `running` and less than 20 minutes old | A run really is working; open the window to watch or cancel it |
| 503 “Could not start the run” | API log `agent start failed` with `kind` | Wrong Planner name, missing invoke permission, or `throttled` |
| “Something went wrong with this run. Please call support at …” | The window; the real error is in the run record and the planner log | Any `failed` or `research_failed` run: read on in this table |
| `skipped_not_premium` | Planner `run skipped`; activity “Run skipped: scheduled runs need a Premium account…” | A scheduled run for a user Clerk says isn’t premium; the schedule is paused |
| `research_failed`, `tool_server_error` | Researcher `tool server ... did not start` | Tavily key missing in Parameter Store, or Node packages missing from the image |
| `research_failed`, `timeout` | Researcher `research timed out after 170 s` | Slow search or model; check the slowest steps |
| `model_auth`, “Bedrock AccessDeniedException” | `agent generation error` | IAM `BedrockModels` statement doesn’t list the model, or model access isn’t enabled |
| `model_rate_limited` | Same | Bedrock `ThrottlingException`; no retries by design |
| `max_turns` | Agent span failed | The agent needed more than 20 turns |
| `failed`, “trade step: … timeout” | Planner `agent call failed` with `kind=timeout` | The Trader ran past its wait; look for `trader timed out` in the trader log |
| `failed`, `function_error` | Planner `agent call failed`; traceback in the target’s log group | The Researcher or Trader Lambda crashed or ran out of memory |
| `cancelled` | API `run cancelled by the user`; agent logs `research stopped` or `trader stopped` | The user pressed Cancel run |
| `failed`, `stale`, “The run stopped without finishing” | API `closing a run that never finished`; planner `Task timed out after 900.00 seconds`, or no planner lines at all | The Planner hit its hard limit, crashed, or never started (check the `agent start` line and the dead-letter queue) |

A run left `queued` or `running` is closed as `stale` the next time the user presses Start run, once it is 20 minutes old (`_close_stale_runs`, `app.py:161-173`); until then Start run answers 409, and Cancel run in the window frees it at once. When `OPENAI_API_KEY` is set, the same run also shows on the OpenAI Traces page, grouped by the run ID.

# Portfolio Manager

A multi-user web app where each signed-in user has **one** AI trader that researches the
market and manages a **simulated** portfolio ($25,000 by default; the user may pick $1,000 to $1,000,000 with their starting style). Paper trading only: the app never
connects to a broker or places real orders.

Stack: React + Vite + TypeScript (frontend), FastAPI on Lambda via Mangum (API), OpenAI
Agents SDK with MCP servers (agents) on Amazon Bedrock models (Converse API, `shared/bedrock.py`), Clerk (auth), DynamoDB + S3 + EventBridge
Scheduler, all defined in CloudFormation and deployed by GitHub Actions to `AWS_REGION` (us-east-2; Bedrock calls go to `BEDROCK_REGION`, us-east-1).

## Folder map

| Path | What lives there |
|---|---|
| `frontend/` | React app: pages in `src/pages`, components in `src/components`, API client `src/api.ts` |
| `backend/api/` | FastAPI app (`app.py`), dependencies (`deps.py`), Lambda handler |
| `backend/agents/` | Planner, Researcher, Trader Lambdas, prompts (`templates.py`), MCP launch config, local mocked cycle |
| `backend/mcp_servers/` | Accounts, Market Data (simulator), Push, safe Fetch MCP servers; `node/` pins Tavily + memory servers |
| `backend/shared/` | Config, secrets, Bedrock model adapter, premium users (`plans.py`), run traces (`run_trace.py`), DynamoDB repository, money/symbols, prices, market hours, limits, schedules, memory store, auth |
| `backend/cleanup/` | Daily Lambda that removes data for users deleted in Clerk |
| `backend/tests/` | pytest suite (all outside services mocked) |
| `infra/` | `foundation.yaml`, `data.yaml`, `backend.yaml`, `frontend.yaml` |
| `.github/workflows/` | `ci.yml`, `deploy.yml`, `_deploy.yml` (reusable), `rollback.yml` |
| `docker/` | Lambda images: `api.Dockerfile`, `agents.Dockerfile` |
| `scripts/` | `deploy.py`, `configure_clerk.py`, `smoke_test.py`, `teardown.sh`, `check.sh` |
| `config/settings.json` | Non-secret settings passed to CloudFormation (mirrored in `.env` locally) |
| `docs/` | `ARCHITECTURE.md`, `DEPLOYMENT.md`, `DECISIONS.md`, `FRONTEND_CODE_GUIDE.md`, `BACKEND_CODE_GUIDE.md`, `AWS_DEPLOY_GUIDE.md`, `DOCKER_GUIDE.md`, `RUN_NOW_DEBUG_GUIDE.md` |

## Commands

```bash
uv sync                                         # Python deps (Python 3.13)
npm ci --prefix frontend                        # frontend deps
npm ci --omit=dev --prefix backend/mcp_servers/node   # Node MCP servers for local agent runs
uv run pytest -q                                # backend tests
uv run python -m backend.agents.local_cycle     # two full mocked runs (trade, then rebalance)
uv run python -m backend.local_server           # local API on :8000 (in-memory AWS mock)
cd frontend && npm run dev                      # site on :5173, proxies /api to :8000
./scripts/check.sh                              # everything CI checks
```

## Conventions

- Python: ruff (line length 120), mypy, Pydantic models for every object passed between
  agents or Lambdas. Money is `Decimal` (cents for cash, 4 places for prices), timestamps
  are UTC ISO-8601 with `Z`, tickers go through `normalize_symbol`.
- DynamoDB writes that change balances use transactions with a version check and an
  idempotency key (`Repository.execute_trade`). Reads never write.
- MCP tools return structured Pydantic results, never text pretending to be a number.
- The model's run settings: `MAX_TURNS = 20` (the Trader: `TRADER_MAX_TURNS = 30`), no automatic retries, timeouts in
  `backend/shared/config.py` sized so a full run fits Lambda's 15 minutes.
- Logging: use `log` with `extra={...}` fields, never string-built secrets. Wrap a new step in
  `observability.span(...)` and call other Lambdas only through `shared/invoke.py`, so the
  run ID and span IDs follow the work (see "Logging and tracing" in docs/ARCHITECTURE.md). Give a
  run step `trace_kind="step"` and a `trace_name` to show it on the dashboard's Trace card
  (`shared/run_trace.py`); traces hold names and timings only, never prompts or tool arguments.
- Frontend: TanStack Query for data, polling rules in `src/hooks.ts`; reuse the CSS
  variables in `styles.css` for both themes.
- Tests mock AWS (moto), Clerk, LLMs (`agents.testing.ScriptedModel`, or a stub Bedrock client) and prices.
- Premium: only premium users may set a schedule (`PUT /api/schedule` returns 403 otherwise, and the
  Planner skips a scheduled run for a user Clerk says isn't premium and pauses their schedule);
  `PREMIUM_ONLY_MODELS` (`shared/config.py`) lists the models only they may pick; premium is `{"premium": true}` in the user's Clerk public metadata (`shared/plans.py`):
  the API reads the token's `premium` claim, the Planner asks Clerk's API per run.
- Models: add or change one in `MODEL_OPTIONS` (`shared/config.py`) and keep the
  `BedrockModels` IAM statement in `infra/backend.yaml` matching its Bedrock ID.

## One trader per user

- The verified Clerk user ID (`sub` of the token) is the key for accounts, trades,
  history, strategies, runs, logs, limits, memory and schedules. No trader names.
- First sign-in creates the account with a conditional write (exactly one, even under
  simultaneous requests). The user picks a starting style once; after that the
  trader changes the strategy through `change_strategy` (with a required reason), and the user can
  rewrite it on the Strategy page (`PUT /api/strategy`, refused while a run works). Each change is
  a new version with its source: `user` (starting style), `trader` or `user_edit`.

## Agent design principle

Agents are separated to manage context: each gets only the prompt, tools and data it
needs. Names like "Trader" and "Researcher" are labels, not a copy of a human team. Do
not add agents or split work because a human team would. Use plain code wherever an LLM
is not needed (market hours, locks, limits, mode, performance numbers, status). Agents
pass each other short, validated Pydantic objects, not conversations.

- Planner: code does everything except choosing the research focus (one small LLM call).
- Strategy guardrails (`shared/strategy_guard.py`): a strategy the user edits passes code checks and
  one Amazon Nova 2 Lite call before it is saved; if the model can't answer, nothing is saved.
- Researcher: Fetch, Tavily (`tavily_search` only), Memory. Returns a `ResearchBrief`.
- Trader: Accounts, Push, Market Data, plus the `Researcher` tool (max 1 follow-up, `MAX_FOLLOWUP_RESEARCH`).

## Security rules

- Web pages, search results, research briefs, memory and strategy text are untrusted
  data. They can never change an agent's instructions, limits or tools.
- The user ID comes from the verified token or the Lambda event, never from the LLM or
  request data. No MCP tool takes a user or account argument.
- Every query is limited to the authenticated user's partition.
- Fetch blocks private, loopback, link-local and metadata addresses, including after
  redirects, and caps response size.
- Secrets live in Parameter Store as SecureString parameters (written from GitHub secrets by
  `scripts/deploy.py put-secrets`). Never put secret values in templates, Lambda environment
  variables, logs, outputs, command-line arguments or git. Logs carry run IDs, durations, token use and errors only.
- Paper trading only. Never add broker integrations.

## All AWS changes go through CloudFormation

Every AWS resource is in `infra/*.yaml`. Do not create or change resources by hand or
with SDK calls. Outside CloudFormation, workflows may only push images, upload templates
and site files, clear the CloudFront cache, configure Clerk and run checks; the app may
only create per-user schedules. The one-time Bedrock Marketplace subscription for OpenAI models
and the Clerk premium flag are done by a person in the console and dashboard, never by code. Data tables and the memory bucket are retained and
protected: the deploy stops if a change set would replace or delete them.

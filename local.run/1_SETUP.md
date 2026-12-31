# 1. Set up the project

You need **Python 3.13**, **uv**, **Node.js 22**, git and the AWS CLI.

```bash
brew install uv node@22 git awscli
git clone https://github.com/kims901/PortfolioManager.git && cd PortfolioManager
uv sync
npm ci --prefix frontend
npm ci --omit=dev --prefix backend/mcp_servers/node
cp .env.example .env
cp frontend/.env.example frontend/.env.local
```

## Fill in `.env` (repo root)

| Variable | What to put there |
| --- | --- |
| `CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY` | Your Clerk development keys (Clerk dashboard, API keys) |
| `TAVILY_API_KEY` | Required: without it the Researcher's search fails |
| `BEDROCK_AWS_PROFILE`, `BEDROCK_REGION` | The AWS profile from [step 2](2_AWS_PROFILE_AND_BEDROCK.md), and `us-east-1` |
| `RUN_EVEN_WHEN_MARKET_IS_CLOSED` | `True` to debug outside 9:30 AM to 4 PM New York time, on weekends and on holidays |
| `MASSIVE_API_KEY` | Optional: live prices and Massive's MCP server, which then needs the install below. Leave it empty for simulated prices |
| `DASHBOARD_REFRESH_SECONDS` | Optional: how often the open dashboard re-prices holdings while the market is open (30 by default, 10 to 300). Restart the local server after changing it; the site needs no restart |

`USE_MANY_MODELS=True` (already in `.env.example`) lets you pick a model for each agent in the
app's Settings page.

## Fill in `frontend/.env.local`

```bash
VITE_CLERK_PUBLISHABLE_KEY=pk_test_...   # the same publishable key as in .env
VITE_CLERK_JWT_TEMPLATE=portfolio-manager
```

## Install Massive's MCP server (only with `MASSIVE_API_KEY`)

With `MASSIVE_API_KEY` set, the Trader starts Massive's MCP server from
`.mcp-massive/bin/mcp_massive` in the repo (`MASSIVE_BIN`, `backend/agents/mcp_config.py:23`).
The setup above doesn't install it, so a run fails with
`tool server massive did not start (FileNotFoundError)` until you do. Install the same pinned
version the Lambda image uses (`docker/agents.Dockerfile`), in its own environment because it
needs MCP SDK 1.x:

```bash
uv venv --python 3.13 .mcp-massive
uv pip install --python .mcp-massive/bin/python \
  "mcp_massive @ https://github.com/massive-com/mcp_massive/archive/c58ec7e4df7482c53fc4adeb2de0e979f77f3a23.tar.gz" \
  "mcp==1.30.0"
test -x .mcp-massive/bin/mcp_massive && echo "Massive MCP server installed"
```

`.mcp-massive/` is in `.gitignore`. To keep it elsewhere, set `MCP_MASSIVE_BIN` in `.env` to the
full path of `mcp_massive`. To skip it, leave `MASSIVE_API_KEY` empty: the Trader then uses the
built-in market server with simulated prices.

## Set up Clerk once

The API only accepts tokens made with its JWT template. Create it once (safe to run again):

```bash
uv run --env-file .env python scripts/configure_clerk.py --template portfolio-manager --audience portfolio-manager-api
```

Without it you can sign in, but every API call answers 401.

## Check the setup without any keys

```bash
uv run python -m backend.agents.local_cycle
```

This runs two whole mocked runs (a trade run, then a rebalance run) with the real Planner,
Researcher, Trader, MCP servers and database code. It should end with `Local cycle: PASSED`.

Next: [2. AWS profile and Bedrock models](2_AWS_PROFILE_AND_BEDROCK.md)

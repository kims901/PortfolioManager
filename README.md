# Portfolio Manager

Each signed-in user gets **one AI trader** that researches the market and manages a
**simulated** $10,000 portfolio. It records a written rationale for every trade, alternates
between looking for new opportunities and rebalancing, and rewrites its own strategy based on
how its trades actually performed.

> **Paper trading only.** The app never connects to a broker or places real orders. Nothing in
> it is financial advice.

- Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Deployment details: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
- What changed from the reference app, and why: [docs/DECISIONS.md](docs/DECISIONS.md)
- Frontend code guide, file by file: [docs/FRONTEND_CODE_GUIDE.md](docs/FRONTEND_CODE_GUIDE.md)
- Backend code guide, file by file: [docs/BACKEND_CODE_GUIDE.md](docs/BACKEND_CODE_GUIDE.md)
- AWS infrastructure and deploy guide, file by file: [docs/AWS_DEPLOY_GUIDE.md](docs/AWS_DEPLOY_GUIDE.md)
- Docker images guide, file by file: [docs/DOCKER_GUIDE.md](docs/DOCKER_GUIDE.md)
- Rules for contributors and AI tools: [CLAUDE.md](CLAUDE.md)

## Accounts and keys you need

| Service | Needed for | Where to get it |
|---|---|---|
| AWS account | Hosting (us-east-1) | aws.amazon.com. An IAM user with admin rights for the first deploy |
| Clerk | Sign-up, sign-in, password reset | clerk.com: create an application; copy the publishable and secret keys |
| OpenAI | The Planner, Researcher and Trader models | platform.openai.com |
| Tavily | Web search for the Researcher | tavily.com (free tier works for light use) |
| Massive (optional) | Live prices and Massive's market data MCP server | massive.com. Without it, prices are simulated |
| Pushover (optional) | Push summaries after each run | pushover.net: create an application for the token; each user adds their own user key in Settings |
| DeepSeek, Google, xAI, OpenRouter (optional) | Other models, when `USE_MANY_MODELS` is true | Each provider's console |

In Clerk, turn on **email verification** and **password** sign-in (Configure > User &
authentication). The API also needs a Clerk JWT template. The deploy workflow creates it in AWS
deployments; for local runs you create it once with the command under **Set up Clerk once** below.

## Local setup

Prerequisites: **Python 3.13**, **uv**, **Node.js 22**, and git.

### macOS

```bash
brew install uv node@22 git          # or install Node 22 from nodejs.org
git clone https://github.com/kims901/PortfolioManager.git && cd PortfolioManager
cp .env.example .env                 # then fill in your Clerk dev keys, OPENAI_API_KEY, TAVILY_API_KEY
cp frontend/.env.example frontend/.env.local   # put the same Clerk publishable key here
uv sync
npm ci --prefix frontend
npm ci --omit=dev --prefix backend/mcp_servers/node
```

### Windows (PowerShell)

```powershell
winget install --id=astral-sh.uv -e
winget install OpenJS.NodeJS.LTS      # Node 22 or newer
git clone https://github.com/kims901/PortfolioManager.git; cd PortfolioManager
Copy-Item .env.example .env
Copy-Item frontend\.env.example frontend\.env.local
uv sync
npm ci --prefix frontend
npm ci --omit=dev --prefix backend/mcp_servers/node
```

### Set up Clerk once

Sign-in only works after your Clerk instance has the JWT template the API checks. Fill in
`CLERK_PUBLISHABLE_KEY` and `CLERK_SECRET_KEY` in `.env` first, then run this once (it is safe
to run again; it updates the template if it already exists):

```bash
uv run --env-file .env python scripts/configure_clerk.py --template portfolio-manager --audience portfolio-manager-api
```

Without it, you can sign in but the dashboard can't load any data.

### Run it

Open the folder in Cursor (or VS Code). The **Run and Debug** panel has launch entries and
`Terminal > Run Task` has tasks for everything below.

```bash
uv run python -m backend.local_server   # API on http://127.0.0.1:8000
cd frontend && npm run dev              # site on http://localhost:5173
```

The local server replaces DynamoDB, S3 and EventBridge Scheduler with an in-memory mock, so it
never touches AWS (and data is lost when you stop it). **Run now** runs a real cycle with your
`.env` keys. Saved schedules do not fire locally.

Without any keys you can still run two complete, fully mocked cycles (one trade run, one
rebalance run) with the real MCP servers and database code:

```bash
uv run python -m backend.agents.local_cycle
```

Checks:

```bash
./scripts/check.sh      # lint, types, tests, build, cfn-lint, actionlint
```

## GitHub secrets

Add these under **Settings > Secrets and variables > Actions > Secrets**:

| Secret | Required |
|---|---|
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Yes, until you switch to the OIDC role |
| `CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY` | Yes (use your Clerk **production** instance keys for a public site) |
| `OPENAI_API_KEY`, `TAVILY_API_KEY` | Yes |
| `MASSIVE_API_KEY`, `PUSHOVER_TOKEN` | Optional |
| `DEEPSEEK_API_KEY`, `GOOGLE_API_KEY`, `GROK_API_KEY`, `OPENROUTER_API_KEY` | Optional |

Changing a secret and re-running the deploy updates it in AWS Systems Manager Parameter Store
(SecureString parameters under `/portfolio-manager/secrets/`).

## First deployment

1. Add the secrets above.
2. Review `config/settings.json` (schedule default, market-hours behaviour, model choice, WAF,
   optional alarm email, budget, custom domain).
3. Merge the pull request into `main` (or run **Actions > deploy > Run workflow**).
4. The workflow runs every check, creates the foundation stack, builds and pushes the two Lambda
   images, configures Clerk, creates the data, backend and frontend stacks, uploads the site and
   runs smoke tests. The job summary shows the **site URL**. The first run takes about 20 to 30
   minutes, mostly CloudFront.
5. In the Clerk dashboard, add the site URL to your production instance's allowed origins if
   Clerk asks for it (Clerk production instances also need your own domain; see
   docs/DEPLOYMENT.md).
6. Optional, recommended: copy the `GitHubDeployRoleArn` from the job summary into a repository
   **variable** named `AWS_DEPLOY_ROLE_ARN`. Later deploys use short-lived OIDC credentials, and
   you can delete the two AWS key secrets.

Then sign up, pick a starting style, turn on the schedule, click **Run now**, and watch the
activity log, trades with rationale, and strategy changes.

Later pushes to `main` update everything with no manual steps. **Actions > rollback** redeploys
an earlier commit.

## Estimated monthly cost

For one or a few users on `gpt-5.4-mini`. New schedules default to once a day at 9:45 on
weekdays (about 21 runs a month); hourly runs during market hours are about 150.

| Item | Estimate |
|---|---|
| CloudFront and AWS WAF, on CloudFront's free flat-rate plan (`USE_CLOUDFRONT_FREE_PLAN`) | $0 (about $7 without the plan) |
| API keys in Parameter Store (standard SecureString parameters) | $0 |
| Lambda, API Gateway, DynamoDB, S3, Scheduler, SQS | $0 to $5 (mostly within free tiers) |
| ECR image storage (last 5 images), CloudWatch logs and alarms | $1 to $3 |
| **AWS total** | **about $1 to $8** |
| OpenAI `gpt-5.4-mini` (at most 20 agent turns and 1 follow-up research per run) | roughly $0.10 to $0.15 per run: about $3 a month once a day, about $20 hourly in market hours |
| Tavily | free tier (1,000 credits a month) covers daily runs; paid plans otherwise |

Model prices were taken from OpenAI's model page in December 2026; check current pricing. Each
run in the app shows its real token count. Set `MONTHLY_BUDGET_USD` and `ALARM_EMAIL` for a
budget alert, and `DAILY_RUN_CAP` to bound model spend per user.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Deploy fails at "Check required secrets" | The error names each missing secret |
| A stack fails | The log lists each failed resource and its reason. A stack whose very first creation failed is deleted and recreated on the next run automatically |
| "This change would replace or delete stored data" | The deploy stopped to protect a table or the memory bucket. Change the template so it updates in place, or run the deploy by hand with the confirmation text if you really mean it |
| Lambda reports image or architecture errors | `LambdaArchitecture` in `infra/backend.yaml` decides the image platform; both must match |
| "ReservedConcurrentExecutions" errors | Leave `AGENT_RESERVED_CONCURRENCY` at 0 on new AWS accounts |
| Sign-in works but every API call returns 401 | The Clerk JWT template exists (the deploy creates it; locally, run the command under **Set up Clerk once**), the site URL is in the API's allowed origins (the deploy sets it), and the frontend was built with the same Clerk instance as `CLERK_SECRET_KEY` |
| Runs say "skipped_market_closed" | Expected outside NYSE hours with live prices. Set `RUN_EVEN_WHEN_MARKET_IS_CLOSED` to true to run anyway |
| Runs say "research_failed" | Check the Tavily key and quota. No trades happen when the first research fails, by design |
| A schedule never runs | Check the dead-letter queue alarm and the planner's CloudWatch logs |
| Local server: "authentication is not configured" | Set `CLERK_PUBLISHABLE_KEY` in `.env` |

## Teardown

Teardown is manual only; pushes never delete stacks.

```bash
./scripts/teardown.sh                # deletes stacks, KEEPS tables and research memory
./scripts/teardown.sh --delete-data  # also deletes all user data and memory (irreversible)
```

The Clerk application and the GitHub secrets are not touched.

# Portfolio Manager

Each signed-in user gets **one AI trader** that researches the market and manages a
**simulated** portfolio ($25,000 unless the user picks another starting amount). It records a written rationale for every trade, alternates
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
- Debugging a Run now end to end (call flow, agent coordination, local and AWS): [docs/RUN_NOW_DEBUG_GUIDE.md](docs/RUN_NOW_DEBUG_GUIDE.md)
- Rules for contributors and AI tools: [CLAUDE.md](CLAUDE.md)

## Accounts and keys you need

| Service | Needed for | Where to get it |
|---|---|---|
| AWS account | Hosting (`AWS_REGION`, us-east-2 now; Bedrock calls go to us-east-1) | aws.amazon.com. An IAM user with admin rights for the first deploy |
| Clerk | Sign-up, sign-in, password reset | clerk.com: create an application; copy the publishable and secret keys |
| Amazon Bedrock (in the same AWS account) | The Planner, Researcher and Trader models: OpenAI gpt-oss-120b by default, with Amazon Nova, other OpenAI models and DeepSeek to choose from | No key to create. The default needs no setup; OpenAI GPT models need a one-time step in the Bedrock console (step 6 under **First deployment**) |
| Tavily | Web search for the Researcher | tavily.com (free tier works for light use) |
| Massive (optional) | Live prices and Massive's market data MCP server | massive.com. Without it, prices are simulated |
| Pushover (optional) | Push summaries after each run | pushover.net: create an application for the token; each user adds their own user key in Settings |
| OpenAI (optional) | Only to view agent traces on the OpenAI Traces page; no model calls use it | platform.openai.com |

In Clerk, turn on **email verification** and **password** sign-in (Configure > User &
authentication). Premium users are marked in Clerk too (step 7 under **First deployment**). The API also needs a Clerk JWT template. The deploy workflow creates it in AWS
deployments; for local runs you create it once with the command under **Set up Clerk once** below.

## Local setup

Prerequisites: **Python 3.13**, **uv**, **Node.js 22**, and git.

### macOS

```bash
brew install uv node@22 git          # or install Node 22 from nodejs.org
git clone https://github.com/kims901/PortfolioManager.git && cd PortfolioManager
cp .env.example .env                 # then fill in your Clerk dev keys and TAVILY_API_KEY
aws configure                        # AWS credentials for Bedrock (or `aws configure sso`); see below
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

The local server replaces DynamoDB, S3 and EventBridge Scheduler with an in-memory mock (data
is lost when you stop it). **Run now** runs a real cycle with your `.env` keys and calls the
models on Amazon Bedrock, the only real AWS service it uses. It signs those calls with the AWS
profile named by `BEDROCK_AWS_PROFILE` in `.env` (default `default`; create it with
`aws configure` or `aws configure sso`), which needs `bedrock:InvokeModel` (see "Amazon
Bedrock" in docs/DEPLOYMENT.md). Saved schedules do not fire locally.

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
| `TAVILY_API_KEY` | Yes |
| `MASSIVE_API_KEY`, `PUSHOVER_TOKEN`, `OPENAI_API_KEY` (traces only) | Optional |

The models need no key: the Lambda roles call Amazon Bedrock with IAM permissions from
`infra/backend.yaml`.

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
6. **Turn on the OpenAI models in Bedrock, once (optional).** The default model, gpt-oss-120b,
   needs nothing. The OpenAI GPT models (GPT-6 Luna, GPT-5.6 Luna, GPT-5.5) are sold through AWS
   Marketplace. As an AWS admin, open Amazon Bedrock in
   us-east-1, open each OpenAI GPT model in the Model catalog, read its license, and send one
   message in the playground. Until then, runs with those models fail with `model_auth`.
7. **Mark premium users in Clerk.** In the Clerk dashboard: **Users**, pick the user,
   **Metadata**, **Public**, set `{"premium": true}`, Save. It applies within about a minute.
   Only premium users may set a schedule, and only they may pick Amazon Nova Pro and OpenAI GPT-5.5.
8. Optional, recommended: copy the `GitHubDeployRoleArn` from the job summary into a repository
   **variable** named `AWS_DEPLOY_ROLE_ARN`. Later deploys use short-lived OIDC credentials, and
   you can delete the two AWS key secrets.

Then sign up, pick a starting style, turn on the schedule, click **Run now** and then **Start run**, and watch the
activity log, trades with rationale, and strategy changes.

Later pushes to `main` update everything with no manual steps. On a new AWS account, choose
the **Paid plan** at sign-up: the Free plan may block the OpenAI models and closes the account
after 6 months or when its credits run out. **Actions > rollback** redeploys
an earlier commit.

## Estimated monthly cost

For one or a few users on the default model, OpenAI gpt-oss-120b on Bedrock. New schedules default to once a day at 9:45 on
weekdays (about 21 runs a month); hourly runs during market hours are about 150.

| Item | Estimate |
|---|---|
| CloudFront (WAF is off, because it can only be created in us-east-1) | $0 to $1; WAF adds about $7 a month when on, or $0 on CloudFront's free flat-rate plan |
| API keys in Parameter Store (standard SecureString parameters) | $0 |
| Lambda, API Gateway, DynamoDB, S3, Scheduler, SQS | $0 to $5 (mostly within free tiers) |
| ECR image storage (last 5 images), CloudWatch logs and alarms | $1 to $3 |
| **AWS total** | **about $1 to $9** |
| Bedrock, OpenAI gpt-oss-120b (at most 20 agent turns and 1 follow-up research per run) | roughly $0.02 to $0.04 per run: under $1 a month once a day, about $3 to $6 hourly in market hours |
| Tavily | free tier (1,000 credits a month) covers daily runs; paid plans otherwise |

Per-run cost by model, for a typical run of about 100,000 input and 8,000 output tokens (Bedrock
prices for US inference profiles, December 2026; check current pricing):

| Model, cheapest first | Per run | Who can pick it |
|---|---|---|
| OpenAI gpt-oss-20b | about $0.01 | everyone, also on a schedule |
| OpenAI GPT-6 Luna | about $0.015 | everyone, also on a schedule |
| OpenAI gpt-oss-120b (default) | about $0.02 | everyone, also on a schedule |
| OpenAI GPT-5.6 Luna | about $0.03 | everyone, also on a schedule |
| Amazon Nova 2 Lite | about $0.055 | everyone, Run now only unless premium |
| DeepSeek V3.1 | about $0.07 | everyone, Run now only unless premium |
| DeepSeek V3.2 | about $0.08 | everyone, Run now only unless premium |
| Amazon Nova Pro | about $0.11 | premium only |
| OpenAI GPT-5.5 | about $0.80 | premium only |

For example, 10 users on a schedule 5 times a day plus 15 Run now runs a day is about 1,365
runs a month, so about $27 on gpt-oss-120b or about $1,100 if everyone used GPT-5.5, plus a paid
Tavily plan at that volume.

Each run's trace (the dashboard's Trace card) adds about 60 small DynamoDB writes per run, a
fraction of a cent, and expires after 30 days.

Each run in the app shows its real token count. Set `MONTHLY_BUDGET_USD` and `ALARM_EMAIL` for a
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
| Scheduled runs say "skipped_market_closed" | Expected outside NYSE hours and on holidays with live prices (`MASSIVE_API_KEY` set). Set `RUN_EVEN_WHEN_MARKET_IS_CLOSED` to true, or leave `MASSIVE_API_KEY` empty locally for simulated prices, to run them anyway. Run now follows `RUN_NOW_WHEN_MARKET_IS_CLOSED` (true by default): it starts and trades at the latest prices Massive has (usually the last close). Set it to false to get “The market is closed” instead |
| Runs say "research_failed" | Check the Tavily key and quota. No trades happen when the first research fails, by design |
| Runs fail with `model_auth` | For an OpenAI GPT model, do the one-time Bedrock console step (step 6 above). Otherwise check the Lambda role's `BedrockModels` permission, or locally the AWS profile in `BEDROCK_AWS_PROFILE` |
| A premium user still sees models marked Premium | Check `{"premium": true}` in their Clerk public metadata, and that the JWT template has the `premium` claim (the deploy sets it; locally, run the command under **Set up Clerk once** again). It applies within about a minute |
| A schedule never runs | Check the dead-letter queue alarm and the planner's CloudWatch logs |
| Local server: "authentication is not configured" | Set `CLERK_PUBLISHABLE_KEY` in `.env` |

## Teardown

Teardown is manual only; pushes never delete stacks.

```bash
./scripts/teardown.sh                # deletes stacks, KEEPS tables and research memory
./scripts/teardown.sh --delete-data  # also deletes all user data and memory (irreversible)
```

The Clerk application and the GitHub secrets are not touched.

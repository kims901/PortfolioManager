# AWS infrastructure and deploy guide

Written Dec 23, 2026, and updated Dec 24, 2026, for `main` after PR #11 (models on Amazon Bedrock, premium users in Clerk).

## How to read this guide

Everything in AWS comes from four CloudFormation templates in `infra/`, deployed by GitHub Actions on every push to `main`, to the Region in `AWS_REGION` (us-east-2 now, because of the account's Region policy; see "AWS Region" in DEPLOYMENT.md), with Bedrock model calls sent to `BEDROCK_REGION` (us-east-1). There is no setup script: you supply settings in `config/settings.json` and keys as GitHub secrets. Two things happen once by hand, outside the deploy: subscribing the AWS account to the OpenAI models on Bedrock (one visit to the Bedrock console), and marking premium users in the Clerk dashboard (section 7). The four stacks are deployed in order, and each is kept small enough to change on its own:

- **foundation**: what deploying needs (image repositories, an artifact bucket, and two IAM roles).
- **data**: everything with state (tables and the memory bucket), retained even if the stack is deleted. The API keys live in Parameter Store, written by the deploy.
- **backend**: the five Lambdas, API Gateway, schedules, alarms and the budget.
- **frontend**: the S3 site, CloudFront with the WAF on the free flat-rate plan, and an optional custom domain.

This guide covers `main` template by template, then the scripts and workflows. The [Frontend code guide](FRONTEND_CODE_GUIDE.md) and [Backend code guide](BACKEND_CODE_GUIDE.md) cover the code these stacks run, and [DEPLOYMENT.md](DEPLOYMENT.md) is the short reference version of this guide.

```mermaid
flowchart TD
  B[Browser] --> CF
  subgraph FE["frontend.yaml: the front door"]
    CF["CloudFront + WAF"] --> S3S["S3 site bucket"]
    FN["React route function"]
  end
  subgraph BE["backend.yaml: the code that runs"]
    GW["API Gateway + JWT check"] --> L["Five Lambdas"]
    SCH["Scheduler, queue, alarms"] --> L
  end
  subgraph DA["data.yaml: state and keys, always kept"]
    T["7 DynamoDB tables"]
    M["S3 memory bucket"]
  end
  PS["Parameter Store: API keys"]
  BR["Amazon Bedrock: the models"]
  subgraph FO["foundation.yaml: what the deploy needs"]
    ECR["2 ECR repositories"]
    AB["Artifact bucket"]
    R["Deploy and CFN roles"]
  end
  CF -- "/api/*" --> GW
  L -- "tables, memory" --> DA
  L -- "API keys" --> PS
  L -- "IAM, no key" --> BR
  GH["GitHub Actions"] -- "pushes images, deploys every stack" --> FO
```

Browser\
frontend.yaml: the front door\
CloudFront + WAF\
S3 site bucket\
React route function\
backend.yaml: the code that runs\
API Gateway + JWT check\
Five Lambdas\
Scheduler, queue, alarms\
data.yaml: state, always kept\
7 DynamoDB tables\
S3 memory bucket\
Parameter Store: API keys\
Amazon Bedrock: the models\
foundation.yaml: what the deploy needs\
2 ECR repositories\
Artifact bucket\
Deploy and CFN roles\
GitHub Actions

The browser only ever talks to CloudFront, which serves the site from S3 and sends `/api/*` to API Gateway. API Gateway checks the Clerk token before any Lambda runs. GitHub Actions is the only thing that changes AWS, and from outside it can only push images and run CloudFormation.

### The files worth reading first

1. `.github/workflows/_deploy.yml`: the deploy, step by step, and what it needs from you.
2. `infra/backend.yaml`: the Lambdas, their permissions, API Gateway and alarms.
3. `infra/data.yaml`: where data and keys live, and why they survive a delete.
4. `scripts/deploy.py`: how each stack is created or updated safely.
5. `config/settings.json`: the settings you choose.

## 1. `infra/foundation.yaml`: what the deploy itself needs

The first stack, `portfolio-manager-foundation`. It holds nothing the app uses at run time, only what deploying needs. The first deploy creates it with your IAM user’s access keys, so that user needs admin rights once; every later stack is created by the role this stack makes.

- **Two ECR repositories** (`ApiRepository`, `AgentsRepository`) for the two Docker images. Tags are immutable (each image is tagged with its commit SHA and can never be overwritten), images are scanned on push, and only the last 5 are kept (storage is billed per GB).
- **Artifact bucket**: private, encrypted, versioned S3 bucket where the deploy uploads CloudFormation templates; files expire after 90 days, and a policy refuses any non-HTTPS request.
- **GitHub OIDC provider**: lets GitHub Actions get short-lived AWS credentials without stored keys. If your account already has one, the workflow detects it and reuses it (`ExistingOidcProviderArn`).
- **`CloudFormationExecutionRole`**: the role CloudFormation assumes to build the data, backend and frontend stacks. It has broad rights on the services the app uses (DynamoDB, S3, Lambda, API Gateway, CloudFront, WAF, Scheduler, SQS, SNS, CloudWatch, ECR, Budgets, ACM, the CloudFront flat-rate plan subscription and a few Route 53 actions), but it can only create IAM roles under the `/portfolio-manager/` path.
- **`GitHubDeployRole`**: the role GitHub Actions can assume through OIDC, and only from this repository’s `main` branch. Its own rights are narrow: run CloudFormation on stacks named `portfolio-manager-*`, pass the execution role, push to the two ECR repositories, write the artifact and site buckets, clear the CloudFront cache, and write the API keys under `/portfolio-manager/secrets/` in Parameter Store. After the first deploy you switch the workflow to this role and delete the access keys (section 7, step 8).

Outputs: the two repository URIs, the artifact bucket name, and the two role ARNs. The `portfolio-manager-*` names in these policies are why `STACK_PREFIX` must stay `portfolio-manager`.

## 2. `infra/data.yaml`: tables and memory

The second stack, `portfolio-manager-data`: everything that holds state. It’s kept separate so the backend and frontend can be changed, rolled back or even deleted without touching data.

- **Eight DynamoDB tables** (accounts, trades, history, strategies, runs, logs, traces, limits), all on-demand billing, encrypted, with point-in-time recovery and deletion protection. Logs, traces and limits have TTL turned on, which is how old log rows, run traces (after 30 days) and expired locks and counters disappear by themselves. The key schemas are the ones `backend/shared/local_infra.py` copies for tests.
- **Memory bucket**: the researcher’s per-user SQLite files. Private, encrypted, versioned (older versions expire after 30 days, keeping the 10 newest), and HTTPS only.
- **No API keys.** They used to be five Secrets Manager secrets ($0.40 each a month). Now the deploy writes each GitHub secret to Parameter Store as a SecureString parameter, `/portfolio-manager/secrets/<NAME>`, which is free for standard parameters. CloudFormation can't create SecureString parameters, which is why this one step happens outside it (`deploy.py put-secrets`). The values never appear in logs, outputs or command lines. Changing a GitHub secret and redeploying updates the parameter, and an empty optional secret removes it; a running Lambda picks the change up at its next cold start.

Every table and the bucket have `DeletionPolicy: Retain` and `UpdateReplacePolicy: Retain`, so deleting the stack, or a change that would replace a resource, never deletes data. Names are generated by CloudFormation, which means a retained table never blocks a fresh deploy. The outputs export each table’s name and ARN and the bucket, and the backend stack imports them (`Fn::ImportValue`).

## 3. `infra/backend.yaml`: the code that runs

The third stack, `portfolio-manager-backend`, about 1,060 lines. It takes the two image digests (never a `latest` tag), the Clerk issuer, audience and allowed origins, and the app settings from `config/settings.json` as parameters, and imports the tables, bucket and secrets from the data stack.

### Lambdas

| Function | Image and handler | Memory | Timeout | Secrets it can read |
| --- | --- | --- | --- | --- |
| api | api image, `backend.api.handler.handler` | 1 GB | 29 s | Clerk, market, push |
| planner | agents image, `backend.agents.planner.handler` | 1 GB | 900 s | Tracing, market, Clerk (premium status) |
| researcher | agents image, `backend.agents.researcher.handler` | 2 GB | 240 s | Tracing, research |
| trader | agents image, `backend.agents.trader.handler` | 2 GB | 560 s | Tracing, market, push |
| cleanup | api image, backend.cleanup.handler.handler | 512 MB | 300 s | Clerk |

Each function has its own IAM role (under `/portfolio-manager/`) with only what it needs: for example, the API role can read and write the tables, delete memory files, manage schedules in the app’s group, pass the scheduler role and invoke the planner, while the researcher role can’t touch schedules at all. The three agent roles also have `bedrock:InvokeModel` on the app’s Bedrock models (the `BedrockModels` statement), which is how the models are called without any API key. The statement allows the `us.` cross-Region inference profiles (`us.amazon.nova-*`, `us.openai.gpt-*`) and the models behind them in any Region, because a US profile can serve a call from us-east-1, us-east-2 or us-west-2, plus the in-Region gpt-oss and DeepSeek models in us-east-1. The roles deliberately have no `aws-marketplace` permissions, so a Lambda can never subscribe the account to a paid model by itself. Each has its own log group with `LOG_RETENTION_DAYS` retention. The environment variables are the ones `backend/shared/config.py` reads: table and bucket names, `SECRETS_PATH` and `SECRET_NAMES` (the Parameter Store keys that function may read; its role allows exactly those), Clerk settings, schedule group, role and dead-letter queue, and the other functions’ names. The three agent functions can share a reserved concurrency (`AGENT_RESERVED_CONCURRENCY`, off by default because new accounts often have too little to reserve), and the architecture defaults to x86\_64 (`LambdaArchitecture`).

### API Gateway

An HTTP API with one Lambda proxy integration (29-second limit) and a JWT authorizer that checks the Clerk token’s issuer and audience before the Lambda runs. `GET /api/health` is the only route with no authorizer; `ANY /api/{proxy+}` covers the rest. Throttling is 25 requests per second with a burst of 50 overall, and tighter on the routes that cost money or touch AWS: `POST /api/runs` 1 per second (burst 3), and saving or deleting a schedule 2 per second (burst 5). The public health check, the only route without sign-in, gets 5 per second (burst 10). These limits are shared by all users, so the API also limits each signed-in user to `API_REQUESTS_PER_MINUTE` requests a minute (25 by default, the `ApiRequestsPerMinute` parameter), counted in the limits table. Access logs record the request ID, IP, route, status, latency and any authorizer error, which is the first place to look if every call returns 401.

### Schedules and failure handling

- **`UserScheduleGroup`**: the EventBridge Scheduler group where the API creates each user’s schedule.
- **`SchedulerRole`**: what EventBridge Scheduler uses to invoke the planner and cleanup functions.
- **`ScheduleDeadLetterQueue`**: an SQS queue (14-day retention) that catches schedule deliveries that failed and failed asynchronous planner invocations. The planner is set to no automatic retries (`PlannerInvokeConfig`), so a failed run is never repeated behind the user’s back.
- **`CleanupSchedule`**: runs the cleanup Lambda every day at 07:15 UTC.

### Alarms and budget

An SNS topic, with an email subscription only if `ALARM_EMAIL` is set (AWS sends a confirmation email you have to click). Alarms fire on: one or more `FailedRuns` (the metric the planner emits) in 5 minutes, any message in the dead-letter queue, and errors in each of the five Lambdas. The code also emits `AgentCallErrors`, `RateLimited` and `ApiErrors` metrics, which have no alarms yet; docs/ARCHITECTURE.md (“Logging and tracing”) shows how to follow one run through all the Lambdas’ logs. With `MONTHLY_BUDGET_USD` above 0 and an alarm email, an AWS Budgets alert emails you at 80% of the actual monthly cost and when the forecast passes 100%.

Outputs: the API endpoint and domain (which the frontend stack uses as CloudFront’s `/api/*` origin), the planner ARN, the schedule group name and the architecture.

## 4. `infra/frontend.yaml`: the site and the front door

The fourth stack, `portfolio-manager-frontend`. CloudFront is the only public address: it serves the React site and forwards `/api/*` to API Gateway, so the browser sees one origin.

- **Site bucket**: private and encrypted, with a policy that lets only this CloudFront distribution read it (Origin Access Control) and refuses non-HTTPS requests. The deploy workflow uploads `frontend/dist` here.
- **`SpaRouterFunction`**: a CloudFront Function on viewer requests to the site. A path with no file extension (like `/home`) or `/` is rewritten to `/index.html`, so refreshing a React route works. It skips `/api/*`, so an API error reaches the browser as the API’s JSON, never as the site’s HTML.
- **Distribution** with two behaviors. The default serves the bucket with CloudFront’s optimized caching, HTTPS redirect and AWS’s managed security headers. `/api/*` goes to the API Gateway domain (from the backend stack) over HTTPS only, with caching off and every viewer header except Host forwarded, which is how the `Authorization` header gets through. It uses the cheapest price class (North America and Europe edge locations) by default.
- **WAF** (when `ENABLE_WAF` is true; off now, because a WAF web ACL for CloudFront can only be created in us-east-1, and the stack's `WafNeedsUsEast1` rule refuses it elsewhere): blocks any IP that sends more than `WAF_RATE_LIMIT` requests (1,000) in 5 minutes. When the free plan is off, it also applies AWS’s managed IP reputation list.
- **`FreePlan`** (when `USE_CLOUDFRONT_FREE_PLAN` and `ENABLE_WAF` are both true; `USE_CLOUDFRONT_FREE_PLAN` is false in `config/settings.json` while the AWS account is on the Free plan): subscribes the distribution and its web ACL to CloudFront’s free flat-rate plan (`AWS::PricingPlanManager::Subscription`, tier `FREE`). The plan covers 1 million requests and 100 GB a month with WAF included and no overage charges, so the web ACL’s monthly charge goes away. It allows no WAF rule groups, which is why the IP reputation rule is dropped. An account allows 3 free plans, and AWS says accounts on the AWS Free Tier plan can’t subscribe; if the frontend stack fails on `FreePlan`, set `USE_CLOUDFRONT_FREE_PLAN` to `false`.
- **Custom domain** (optional): set `DOMAIN_NAME` with either an ACM certificate ARN requested in us-east-1 (`CERTIFICATE_ARN`, whatever `AWS_REGION` is) or, only when the stack is in us-east-1, a Route 53 hosted zone (`HOSTED_ZONE_ID`). With a zone and no certificate, the stack creates and validates the certificate itself and adds the DNS alias record. Without a domain, the site is at the `*.cloudfront.net` address.

Outputs: `SiteUrl` (the custom domain if set, otherwise CloudFront), `CloudFrontUrl`, the distribution ID and the bucket name. The deploy feeds the two URLs back into the backend stack as `CLERK_AUTHORIZED_PARTIES`.

## 5. Scripts (`scripts/`)

**`scripts/deploy.py`**: the helper the workflow calls for every AWS step, so there’s no setup script or console step. Its subcommands:

- `config` prints `config/settings.json` as `KEY=VALUE` lines for the workflow’s environment, and `architecture` reads the Lambda architecture from `backend.yaml`.
- `oidc-provider` finds an existing GitHub OIDC provider in the account, so the foundation stack reuses it instead of failing on a duplicate.
- `stack NAME TEMPLATE` creates or updates one stack, always through a change set. “No changes” counts as success. Templates over 51 KB go through the artifact bucket. Before it executes an update, it checks the change set for any replacement or removal of a DynamoDB table or the memory bucket, and stops with the resource’s name unless the run was started by hand with the words `I understand data will be replaced` (the site and artifact buckets may be replaced freely). A stack whose very first creation failed is deleted and created again; a stack that ever worked is never deleted. New stacks get termination protection, and failures print each failed resource with its reason.
- `outputs NAME` prints a stack’s outputs as JSON.
- `put-secrets --path /portfolio-manager/secrets NAME ...` writes each named environment variable to Parameter Store as a SecureString parameter, or deletes the parameter when the value is empty.

Secret values are read from environment variables named on the command line, never passed as arguments or printed.

**`scripts/configure_clerk.py`**: creates or updates the Clerk JWT template (`portfolio-manager`, with `aud` set to `portfolio-manager-api` and a `premium` claim copied from the user’s public metadata, `{{user.public_metadata.premium || false}}`, with a 60-second lifetime) through Clerk’s Backend API, and derives the issuer URL from the publishable key. You never set the template up by hand; locally, run it again after pulling a change to the template.

**`scripts/smoke_test.py`**: after each deploy, checks that `/` and `/home` return the app page, `/api/health` returns 200 ok, and `/api/portfolio` returns a JSON 401 without a login (not HTML, which would mean the routing is wrong). It retries for about 5 minutes because a new CloudFront distribution takes a while to come up.

**`scripts/check.sh`**: everything CI checks, on your machine: ruff, format check, mypy, pytest, cfn-lint on the templates, actionlint on the workflows, and the frontend lint, types, tests and build. Run it before you push to `main`.

**`scripts/teardown.sh`**: manual only, never run by a workflow. It asks you to type the stack prefix, then empties the site bucket, deletes the frontend stack, deletes every user’s schedule, deletes the backend and data stacks, and finally the foundation stack. Tables and the memory bucket are kept unless you pass `--delete-data`, which removes them for good.

## 6. GitHub Actions workflows (`.github/workflows/`)

Every merge or push to `main` deploys to AWS. Pull requests and other branches only run checks. All third-party actions are pinned to full commit SHAs, workflows get the minimum permissions (`contents: read`, plus `id-token: write` only for the deploy job), and only one deploy runs at a time (`concurrency: deploy-production`), never cancelled midway.

**`ci.yml`**: checks only, with no AWS access. Runs on pull requests and on pushes to any branch except `main`, and is also called first by the deploy and rollback workflows. Three jobs run side by side:

- **backend**: installs from the lockfile, installs and audits the Node MCP servers, ruff lint and format check, mypy, pytest, and `pip-audit` on the exported dependencies.
- **frontend**: `npm ci`, lint, type check, tests, a production build with a placeholder Clerk key, and `npm audit`.
- **infra**: cfn-lint on the four templates, actionlint on the workflows, a syntax check of the shell scripts, and a gitleaks scan of the whole git history for committed secrets.

**`deploy.yml`**: on every push to `main`, and from the **Run workflow** button. It runs `ci.yml` on the commit, then `_deploy.yml`. The button has one optional input: the exact words `I understand data will be replaced`, the only way to let a deploy replace or delete a table or the memory bucket.

**`_deploy.yml`**: the deploy itself, a reusable workflow (up to 2 hours):

1. Checks the required secrets and names any that are missing: `CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY`, `TAVILY_API_KEY`, and `AWS_ACCESS_KEY_ID` with `AWS_SECRET_ACCESS_KEY` unless the `AWS_DEPLOY_ROLE_ARN` variable is set.
2. Reads `config/settings.json` and the Lambda architecture.
3. Gets AWS credentials: the OIDC role if `AWS_DEPLOY_ROLE_ARN` is set, otherwise the access keys.
4. Deploys the foundation stack, reusing an existing GitHub OIDC provider if there is one.
5. Builds the api and agents images for the template’s architecture, tags them with the commit SHA and pushes them to ECR. If that tag already exists (a rollback or a re-run), it reuses the image instead of rebuilding. It passes the images to CloudFormation by digest.
6. Creates or updates the Clerk JWT template, with its `aud` and `premium` claims, and works out the issuer (`configure_clerk.py`).
7. Writes the API keys to Parameter Store, then deploys the data stack.
8. Deploys the backend stack, then the frontend stack. If the site’s address changed (always on the first deploy, or after adding a domain), it updates the backend again so `CLERK_AUTHORIZED_PARTIES` has the new address.
9. Builds the React app with the Clerk publishable key and template name, uploads `assets/` with a one-year immutable cache and everything else with `no-cache`, and clears the CloudFront cache.
10. Runs the smoke tests against the site.
11. Writes a summary with the site URL, each step’s result, and the deploy role ARN to switch to.

**`rollback.yml`**: manual. From the `main` branch, **Run workflow** with a full 40-character commit SHA. It runs the checks and the same deploy for that commit, so its code, templates and site go live again; data, memory and schedules are kept, and the change-set check still protects data.

## 7. Your first deploy, in order

Nothing in AWS is created by hand; you only supply settings and keys, and GitHub Actions does the rest.

1. **Choose your settings** in `config/settings.json`. Worth setting before the first run: `ALARM_EMAIL` (alarms and budget alerts go nowhere without it), `MONTHLY_BUDGET_USD` (needs the email), `DAILY_RUN_CAP`, and whether to keep `ENABLE_WAF` on. Leave `STACK_PREFIX` as it is, and set `AWS_REGION` to the Region your account may build in (AWS Settings, Projects shows it for an account made with the newer sign-up). A change to this file pushed to `main` starts a deploy, so commit it last, or make it in the same pull request you merge to deploy.
2. **Create an AWS access key for the first run**: an IAM user with admin rights, because the first foundation deploy has to create IAM roles and the OIDC provider. After that, the workflow can switch to the narrow OIDC role (step 8). On a brand-new AWS account, choose the **Paid plan** at sign-up: it gets the same $100 to $200 in credits, but the Free plan closes the account after 6 months or when credits run out, may block AWS Marketplace models such as the OpenAI ones, and can’t use CloudFront’s free flat-rate plan.
3. **Pick the Clerk instance**: a development instance works on the `*.cloudfront.net` address and is fine for trying it. A production instance needs a domain you own: set `DOMAIN_NAME` with `HOSTED_ZONE_ID` (or `CERTIFICATE_ARN`) and add the DNS records Clerk shows. The deploy creates the JWT template in whichever instance the keys belong to.
4. **Add the GitHub secrets** under Settings, Secrets and variables, Actions. Required: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY`, `TAVILY_API_KEY`. Optional: `MASSIVE_API_KEY` (live prices, and runs skipped outside market hours), `PUSHOVER_TOKEN`, and `OPENAI_API_KEY` (only to send agent traces to the OpenAI Traces page). The models run on Amazon Bedrock with the Lambda roles, so there’s no model key to add.
5. **Run the deploy**: Actions, deploy, Run workflow (or merge to `main`). The first run is the slowest because it builds both images and creates the CloudFront distribution. The run’s summary shows the site URL. If `ALARM_EMAIL` is set, confirm the subscription email from AWS.
6. **Turn on the OpenAI models in Bedrock, once (optional)**: the default model, OpenAI gpt-oss-120b, needs nothing. The OpenAI GPT models (GPT-6 Luna, GPT-5.6 Luna, GPT-5.5) are sold through AWS Marketplace, and the first call subscribes the account. Signed in to the AWS console as an admin, open Amazon Bedrock in us-east-1, then for each OpenAI GPT model open it in the Model catalog, read its license, and send one message in the playground. Until then, runs with those models fail with `model_auth`. Amazon, gpt-oss and DeepSeek models need no step.
7. **Mark premium users in Clerk**: in the Clerk dashboard, open **Users**, pick the user, and under **Metadata** set **Public** to `{"premium": true}`. It applies within about a minute. Premium users may pick Amazon Nova Pro and OpenAI GPT-5.5, and any model for scheduled runs.
8. **Switch to OIDC**: set the repository variable `AWS_DEPLOY_ROLE_ARN` to the `GitHubDeployRoleArn` value from the summary, run the deploy once more to confirm it works, then delete the two `AWS_*` secrets and deactivate that access key in IAM.
9. **Sign up on the site**, pick a style and press Run now. Follow the run on the Schedule page; if anything fails, the CloudWatch logs for the planner, researcher and trader functions have the run ID and the error.

To change a setting or a key later, update `config/settings.json` or the GitHub secret and deploy again. To go back to an earlier version, use the rollback workflow. To remove everything, run `./scripts/teardown.sh` from a machine with AWS credentials.

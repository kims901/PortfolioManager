# Decisions

## What changed from the reference app, and why

| Reference | Now | Why |
|---|---|---|
| Four fixed traders (Warren, George, Ray, Cathie), no login | Clerk sign-in; each user has exactly one trader and one account | Multi-user app. The verified Clerk user ID is the key for every record |
| Trader names as keys, and a `name` argument on every tool | User ID from the token (API) or the Lambda event (agents). No tool takes a name | The LLM can never choose whose account it touches |
| 2x2 grid, returns ranking, leader highlight | One full-width dashboard | Only one trader per user |
| `trading_floor.py` endless loop | EventBridge Scheduler, one schedule per user, created by the API | Lambda has no long-running loop; users control their own schedule |
| `do_trade` flag in memory | `next_mode` in DynamoDB, switched only after a successful run | Lambda memory does not persist between invocations |
| Mode always alternates | Run now shows `next_mode` picked and lets the user switch it for that run; the pick is not saved, and the flip after a good run goes from the mode that ran | One tap still starts a run; saving the pick could leave someone in trade mode forever, never rebalancing. Scheduled runs can't ask anyone, so they keep alternating |
| SQLite `accounts.db` | DynamoDB tables | Serverless, multi-user, transactions |
| Local `memory/{name}.db` files | `memory/{user_id}/memory.db` in a private, encrypted, versioned S3 bucket | Lambda storage is temporary; per-user isolation |
| `npx`/`uvx` at runtime | Pinned packages in the Lambda image (`package-lock.json`, commit-pinned Massive server) | Reproducible, no runtime downloads |
| `mcp-server-fetch` | Own Fetch server (`backend/mcp_servers/fetch_server.py`) | The reference server does not block internal or metadata addresses. Ours checks at connect time, after redirects, and caps size |
| Investor names in `reset.py` | Styles Patience, Bold, Systematic, Crypto with the same strategies, names removed | Spec |
| Strategy changes had no record | Every version saved with date, run ID, reason and portfolio value at the time; `change_strategy` requires a reason | Lets the trader and the user see what changed and why |
| The trader saw only its account JSON | Code-calculated facts before each run: realized and unrealized profit per position, win rate, total return, return since the last strategy change, past rationales | Gives the trader facts to learn from instead of asking an LLM to do arithmetic |
| The trader called the researcher freely | Initial research is chosen by the Planner and done before the Trader starts; the Trader may ask at most 1 follow-up (2 before the December cost cuts), one at a time | Bounded cost and time; fits Lambda's 15 minutes |
| Dark dashboard with yellow accents (reference `styles.css`) | A light, professional look by default with a matching dark theme: blue accent, KPI tiles, allocation, a holdings table, and original SVG illustrations on the landing and sign-in pages | Requested by the owner after reviewing screenshots. The dark theme is still one click away |
| One model per trader, used by the trader and its researcher | Separate trader and researcher model settings (`trader_model`, `researcher_model`); an older account with only `model` uses it for both | Requested by the owner, so a cheaper model can do research while a stronger one makes the trading decisions, or the reverse |
| Planner model fixed (`PLANNER_MODEL`) | A `planner_model` setting beside the other two, in Settings and on the schedule, with the same premium rules; `PLANNER_MODEL` (gpt-oss-120b) is the fallback | Requested by the owner, so users can choose the model that decides what each run researches |
| Models called through each provider's API (OpenAI by default) | All models on Amazon Bedrock through the Converse API, with our own Agents SDK model class (`shared/bedrock.py`); OpenAI gpt-oss-120b on Bedrock by default (Amazon Nova 2 Lite at first, then GPT-6 Luna) | Requested by the owner. No model keys to store (IAM instead), one bill, and one code path for Amazon, OpenAI and DeepSeek models. Converse is used because Nova supports neither Chat Completions nor native JSON-schema output, so structured output is asked for in the prompt, checked, and retried once |
| Every user could pick any model | Premium users, marked with `{"premium": true}` in Clerk public metadata, may pick any model. Everyone else can't pick Amazon Nova Pro or OpenAI GPT-5.5, and only premium users may set a schedule (with its own model choices on the Schedule page) | Requested by the owner to bound model cost. Clerk metadata was chosen over an email list in Parameter Store: it follows the user if their email changes, needs no AWS step, and applies within a minute through the token. The Planner asks Clerk per run because runs have no token |
| No Planner | A Planner Lambda: code for hours, locks, limits, mode, ordering and status; one LLM call for the research focus | Use plain code wherever an LLM is not needed |

## Problems in the reference that were fixed (each has a test in `backend/tests/test_reference_fixes.py`)

1. **Text from `-> float` tools.** `buy_shares`/`sell_shares` were declared `-> float` but returned
   text; with the current MCP SDK the trade was saved and then reported as an error, which could
   cause duplicate trades. They now return a structured `TradeResult`, and repeated identical
   trades in a run are recognised by an idempotency key.
2. **Negative quantities.** Every trade tool now requires a positive whole number (schema
   `minimum: 1` and a check in code).
3. **Silent switch to simulated prices.** If Massive is configured and has no price, the symbol
   has no price and is not traded. Real and simulated prices are never mixed.
4. **Market status failure meant open.** Market hours now come from the NYSE exchange calendar
   (`exchange_calendars`, with holidays and early closes). Any failure means closed.
5. **Reads wrote history.** Reading an account no longer writes. Portfolio value is saved after
   each trade and once at the end of each run.
6. **Lost updates.** Trades no longer load and save the whole account. A DynamoDB transaction
   updates the account guarded by a version number, stores the trade, claims an idempotency key
   and counts the trade against a per-run limit; conflicts are retried.
7. **Average cost counted sold shares.** Each position stores the cost of the shares currently
   held; selling removes cost at the average, and realized profit is stored on the sell.
8. **Trace ID parsing.** The activity log takes the user and run from trace metadata.
9. **Types.** Tickers are normalized, money is `Decimal`, and timestamps are UTC.

## Model IDs (checked December 24, 2026, on AWS's Bedrock model cards)

All models run on Amazon Bedrock. The app stores a short ID per account and maps it to the
Bedrock ID in `backend/shared/config.py` (`MODEL_OPTIONS`).

| App ID | Bedrock ID | Status | Notes |
|---|---|---|---|
| `amazon.nova-2-lite` | `us.amazon.nova-2-lite-v1:0` | Active | Converse only; no native structured outputs |
| `amazon.nova-pro` | `us.amazon.nova-pro-v1:0` | Active (first-generation Nova) | Nova 2 Pro is still in preview, so it isn't offered |
| `openai.gpt-5.6-luna` | `us.openai.gpt-5.6-luna` | Active | OpenAI's fast, low-cost model; the closest match to `gpt-5.4-mini`, which isn't on Bedrock |
| `openai.gpt-5.5` | `us.openai.gpt-5.5` | Active | Replaces the direct-API `gpt-5.5` |
| `openai.gpt-6-luna` | `us.openai.gpt-6-luna` | Active | Cheapest GPT model on Bedrock; the nearest match to GPT-5 nano and mini, which are only on OpenAI's own API. The default until Dec 31, 2026 |
| `openai.gpt-oss-120b` | `openai.gpt-oss-120b-1:0` | Active (in-Region only) | Default model and the Planner's default since Dec 31, 2026 (owner's choice): open-weight, no Marketplace subscription, so it works on AWS plans that block Marketplace models |
| `openai.gpt-oss-20b` | `openai.gpt-oss-20b-1:0` | Active (in-Region only) | Open-weight; no Marketplace subscription |
| `deepseek.v3.2` | `deepseek.v3.2` | Active (in-Region only) | DeepSeek V4 isn't on Bedrock, so this replaces `deepseek-v4-flash` |
| `deepseek.v3.1` | `deepseek.v3-v1:0` | Legacy, retires March 30, 2027 | DeepSeek-R1 is also on Bedrock but isn't offered: it's legacy and doesn't list tool use, which the Trader needs |

Gemini and Grok were dropped from the list: Gemini isn't on Bedrock, and the owner asked for
Amazon, OpenAI and DeepSeek models. Accounts that saved an old model ID fall back to the default.

## Other choices

- **Two container images** (`api` for api and cleanup; `agents` for planner, researcher and
  trader, which need Node and the MCP servers). Each Lambda picks its handler with
  `ImageConfig.Command`. Images are deployed by digest.
- **Massive's MCP server runs in its own virtual environment** with `mcp==1.30.0`, because it is
  written for MCP SDK 1.x (the reference ran it with `mcp<2`), while the app uses MCP SDK 2.x.
- **Python MCP servers run as stdio subprocesses** of the agent Lambdas, as in the reference. They
  receive only the environment they need (table names, AWS credentials, the user and run IDs,
  and the one key they use).
- **The memory file** is locked per user (DynamoDB), downloaded to a unique `/tmp` folder,
  checkpointed with SQLite after the server exits so the write-ahead log is folded in, uploaded
  with `If-Match` (or `If-None-Match: *` for a new file), and the folder is always deleted.
- **Allowed origins for tokens** (`azp`) are the CloudFront URL and any custom domain; the first
  deploy updates the backend once more after the frontend exists.
- **The Planner's focus call falls back to a code-chosen focus** if it fails, because the focus is
  only a hint for research; a failed **research** step, by contrast, stops the run.
- **API JSON uses numbers for display**; all stored amounts and all calculations use `Decimal`.
- **Cleanup** deletes a user's data only when Clerk answers 404 with `resource_not_found`. Any
  error, timeout or other answer leaves the data alone.
- **Local development** uses an in-memory moto server for DynamoDB, S3 and Scheduler. The only
  real AWS service a local run uses is Bedrock, signed with the profile in `BEDROCK_AWS_PROFILE`.
- **Run now starts when the market is closed** (owner's request, Jan 2027), controlled by its own
  setting, `RUN_NOW_WHEN_MARKET_IS_CLOSED` (on by default). With live prices the Trader is told the
  market is closed and trades at the latest price Massive has (last trade, else snapshot, else
  previous close: on a weekend, usually Friday's close or a later after-hours trade). Scheduled
  runs keep their own setting, `RUN_EVEN_WHEN_MARKET_IS_CLOSED` (off), so a schedule doesn't repeat
  the same trades on stale weekend prices.

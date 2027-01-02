"""Runtime settings, read once from environment variables.

Locally they come from `.env` (see `.env.example`); in AWS they come from
CloudFormation parameters that the templates pass to each Lambda as plain
environment variables. Secret values never live here: see `secrets.py`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ModelOption:
    """One model a user can pick. All of them run on Amazon Bedrock through the Converse API.

    id is what the app stores on an account; bedrock_id is the Bedrock model or inference
    profile ID (a "us." prefix is a US cross-Region inference profile, which keeps requests
    in US Regions)."""

    id: str
    label: str
    provider: str
    bedrock_id: str
    max_tokens: int = 8000  # per model call; includes reasoning tokens for OpenAI models


MODEL_OPTIONS: tuple[ModelOption, ...] = (
    ModelOption("amazon.nova-2-lite", "Amazon Nova 2 Lite", "Amazon", "us.amazon.nova-2-lite-v1:0"),
    ModelOption("amazon.nova-pro", "Amazon Nova Pro", "Amazon", "us.amazon.nova-pro-v1:0"),
    ModelOption("openai.gpt-6-luna", "OpenAI GPT-6 Luna", "OpenAI", "us.openai.gpt-6-luna", 16000),
    ModelOption("openai.gpt-5.6-luna", "OpenAI GPT-5.6 Luna", "OpenAI", "us.openai.gpt-5.6-luna", 16000),
    ModelOption("openai.gpt-5.5", "OpenAI GPT-5.5", "OpenAI", "us.openai.gpt-5.5", 16000),
    # OpenAI's open-weight models: in-Region only, and no Marketplace subscription needed.
    ModelOption("openai.gpt-oss-120b", "OpenAI gpt-oss-120b", "OpenAI", "openai.gpt-oss-120b-1:0", 16000),
    ModelOption("openai.gpt-oss-20b", "OpenAI gpt-oss-20b", "OpenAI", "openai.gpt-oss-20b-1:0", 16000),
    ModelOption("deepseek.v3.2", "DeepSeek V3.2", "DeepSeek", "deepseek.v3.2"),
    # Legacy on Bedrock; AWS retires it on March 30, 2027.
    ModelOption("deepseek.v3.1", "DeepSeek V3.1", "DeepSeek", "deepseek.v3-v1:0"),
)
MODELS_BY_ID = {m.id: m for m in MODEL_OPTIONS}
DEFAULT_MODEL = "openai.gpt-oss-120b"
PLANNER_MODEL = "openai.gpt-oss-120b"  # the Planner's model when the user hasn't picked one
# The models a user may pick in /settings when USE_MANY_MODELS is true.
SELECTABLE_MODELS = [m.id for m in MODEL_OPTIONS]
MODEL_LABELS = {m.id: m.label for m in MODEL_OPTIONS}
MODEL_PROVIDERS = {m.id: m.provider for m in MODEL_OPTIONS}
# Premium users (premium in Clerk public metadata, see shared/plans.py) may pick any model and are the
# only users who may set a schedule. Everyone else:
PREMIUM_ONLY_MODELS = frozenset({"amazon.nova-pro", "openai.gpt-5.5"})  # never for standard users
SCHEDULE_NEEDS_PREMIUM = "Only Premium clients can set the schedule."

INITIAL_BALANCE = "25000"  # default starting cash for new and reset accounts (kept on the account as starting_balance)
MIN_STARTING_CASH = 1_000  # whole dollars a user may choose when picking a starting style
MAX_STARTING_CASH = 1_000_000
LEGACY_INITIAL_BALANCE = "10000"  # accounts created before starting_balance was stored began with this


def starting_balance(account: dict[str, Any] | None) -> Decimal:
    """The cash this account started with, for profit and loss. Older accounts have no field: $10,000."""
    value = (account or {}).get("starting_balance")
    return Decimal(str(value)) if value is not None else Decimal(LEGACY_INITIAL_BALANCE)


SPREAD = "0.002"
MAX_TURNS = 20  # lower = fewer tokens per run; a run that needs more turns fails with max_turns
# The Trader makes one tool call per turn (parallel tool calls are off, so trades stay in order), and
# a normal run spends turns on a follow-up question, several price lookups, the trades, the push and
# its appraisal, so it gets more turns than the Researcher. Each extra turn resends the conversation.
TRADER_MAX_TURNS = 30
MAX_FOLLOWUP_RESEARCH = 1
MAX_TRADES_PER_RUN = 10
MAX_STRATEGY_CHARS = 4000
MAX_RATIONALE_CHARS = 1000
MAX_QUANTITY = 1_000_000
MIN_SCHEDULE_MINUTES = 15
DEFAULT_TIMEZONE = "America/New_York"
LOG_TTL_DAYS = 14
# Run traces (the dashboard's Trace card) are kept this long, then DynamoDB removes them.
TRACE_TTL_DAYS = 30
# At most this many trace spans are saved by one Lambda for one run (a run normally has 30 to 80).
MAX_TRACE_SPANS = 300

# Time budget for one run. Lambda stops at 900 s; everything below fits inside it,
# leaving the Planner time to save a final status even when a step times out.
PLANNER_FOCUS_TIMEOUT_S = 45
RESEARCHER_AGENT_TIMEOUT_S = 170  # the Researcher Lambda itself has 240 s
RESEARCHER_LAMBDA_TIMEOUT_S = 240
TRADER_AGENT_TIMEOUT_S = 480  # includes the follow-up research call(s), MAX_FOLLOWUP_RESEARCH
TRADER_LAMBDA_TIMEOUT_S = 560
MODEL_CALL_TIMEOUT_S = 90
MCP_SESSION_TIMEOUT_S = 60


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    try:
        return int(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def load_dotenv_if_local() -> None:
    """Read a .env file at the repository root for local runs. Never used in Lambda."""
    if os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        return
    path = Path(__file__).resolve().parents[2] / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# Placeholder shown to users until SUPPORT_PHONE is set (.env locally, the repository variable in AWS).
DEFAULT_SUPPORT_PHONE = "xxx-xxx-xxxx"


@dataclass(frozen=True)
class Settings:
    region: str = "us-east-1"
    bedrock_region: str = "us-east-1"  # Region that receives Bedrock calls (cross-Region profiles start here)
    bedrock_profile: str = ""  # local runs only: AWS profile for Bedrock (the local server fakes other credentials)
    local_mode: bool = False
    run_every_n_minutes: int = 60
    run_even_when_market_is_closed: bool = False  # scheduled runs only
    run_now_when_market_is_closed: bool = True  # Run now only: start it (at the latest prices) when NYSE is closed
    use_many_models: bool = False
    daily_run_cap: int = 24
    api_requests_per_minute: int = 25  # per signed-in user; 0 turns the limit off
    accounts_table: str = "pm-accounts"
    trades_table: str = "pm-trades"
    history_table: str = "pm-history"
    strategies_table: str = "pm-strategies"
    runs_table: str = "pm-runs"
    logs_table: str = "pm-logs"
    traces_table: str = "pm-traces"
    limits_table: str = "pm-limits"
    memory_bucket: str = "pm-memory"
    secrets_path: str = ""  # Parameter Store path of the API keys, e.g. /portfolio-manager/secrets
    secret_names: list[str] = field(default_factory=list)  # the keys this Lambda may read
    clerk_issuer: str = ""
    clerk_audience: str = "portfolio-manager-api"
    clerk_authorized_parties: list[str] = field(default_factory=list)
    schedule_group: str = "portfolio-manager"
    scheduler_role_arn: str = ""
    schedule_dlq_arn: str = ""
    planner_function: str = "planner"
    researcher_function: str = "researcher"
    trader_function: str = "trader"
    support_phone: str = DEFAULT_SUPPORT_PHONE  # shown to users when a run fails


def allowed_models(settings: Settings, *, premium: bool = False) -> list[str]:
    """The models a user may pick, for Run now and (premium users only) for their schedule."""
    if not settings.use_many_models:
        return [DEFAULT_MODEL]
    if premium:
        return list(SELECTABLE_MODELS)
    return [m for m in SELECTABLE_MODELS if m not in PREMIUM_ONLY_MODELS]


def user_models(
    account: dict[str, Any], settings: Settings, *, premium: bool = False, scheduled: bool = False
) -> tuple[str, str]:
    """Return (trader_model, researcher_model) for an account.

    Run now uses the account's choices; scheduled runs use the schedule's own choices. Each role
    has its own setting. An older account may only have the single "model" field, which then
    applies to Run now for both roles. Anything not allowed for this user and kind of run falls
    back to the default, so removing a premium user takes effect at their next run.
    """
    allowed = allowed_models(settings, premium=premium)
    source = (account.get("schedule") or {}) if scheduled else account
    legacy = None if scheduled else account.get("model")

    def pick(value: Any) -> str:
        chosen = value or legacy or DEFAULT_MODEL
        return chosen if chosen in allowed else DEFAULT_MODEL

    return pick(source.get("trader_model")), pick(source.get("researcher_model"))


def user_planner_model(
    account: dict[str, Any], settings: Settings, *, premium: bool = False, scheduled: bool = False
) -> str:
    """Return the model the Planner uses to choose what to research for an account.

    Same rules as user_models: Run now uses the account's choice, scheduled runs the schedule's,
    and anything this user may not pick falls back. The fallback is PLANNER_MODEL, and the older
    single "model" field does not apply, since the Planner's model was fixed before.
    """
    allowed = allowed_models(settings, premium=premium)
    source = (account.get("schedule") or {}) if scheduled else account
    chosen = source.get("planner_model") or PLANNER_MODEL
    return chosen if chosen in allowed else PLANNER_MODEL


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    load_dotenv_if_local()
    return Settings(
        region=os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1")),
        bedrock_region=os.getenv("BEDROCK_REGION")
        or os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1")),
        bedrock_profile=os.getenv("BEDROCK_AWS_PROFILE", "").strip(),
        local_mode=_bool("LOCAL_MODE", False),
        run_every_n_minutes=max(MIN_SCHEDULE_MINUTES, _int("RUN_EVERY_N_MINUTES", 60)),
        run_even_when_market_is_closed=_bool("RUN_EVEN_WHEN_MARKET_IS_CLOSED", False),
        run_now_when_market_is_closed=_bool("RUN_NOW_WHEN_MARKET_IS_CLOSED", True),
        use_many_models=_bool("USE_MANY_MODELS", False),
        daily_run_cap=_int("DAILY_RUN_CAP", 24),
        api_requests_per_minute=_int("API_REQUESTS_PER_MINUTE", 25),
        accounts_table=os.getenv("ACCOUNTS_TABLE", "pm-accounts"),
        trades_table=os.getenv("TRADES_TABLE", "pm-trades"),
        history_table=os.getenv("HISTORY_TABLE", "pm-history"),
        strategies_table=os.getenv("STRATEGIES_TABLE", "pm-strategies"),
        runs_table=os.getenv("RUNS_TABLE", "pm-runs"),
        logs_table=os.getenv("LOGS_TABLE", "pm-logs"),
        traces_table=os.getenv("TRACES_TABLE", "pm-traces"),
        limits_table=os.getenv("LIMITS_TABLE", "pm-limits"),
        memory_bucket=os.getenv("MEMORY_BUCKET", "pm-memory"),
        secrets_path=os.getenv("SECRETS_PATH", "").rstrip("/"),
        secret_names=[n.strip() for n in os.getenv("SECRET_NAMES", "").split(",") if n.strip()],
        clerk_issuer=os.getenv("CLERK_ISSUER", "").rstrip("/"),
        clerk_audience=os.getenv("CLERK_AUDIENCE", "portfolio-manager-api"),
        clerk_authorized_parties=[
            p.strip().rstrip("/") for p in os.getenv("CLERK_AUTHORIZED_PARTIES", "").split(",") if p.strip()
        ],
        schedule_group=os.getenv("SCHEDULE_GROUP", "portfolio-manager"),
        scheduler_role_arn=os.getenv("SCHEDULER_ROLE_ARN", ""),
        schedule_dlq_arn=os.getenv("SCHEDULE_DLQ_ARN", ""),
        planner_function=os.getenv("PLANNER_FUNCTION", "planner"),
        researcher_function=os.getenv("RESEARCHER_FUNCTION", "researcher"),
        trader_function=os.getenv("TRADER_FUNCTION", "trader"),
        support_phone=os.getenv("SUPPORT_PHONE", "").strip() or DEFAULT_SUPPORT_PHONE,
    )

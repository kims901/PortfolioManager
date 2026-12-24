"""Runtime settings, read once from environment variables.

Locally they come from `.env` (see `.env.example`); in AWS they come from
CloudFormation parameters that the templates pass to each Lambda as plain
environment variables. Secret values never live here: see `secrets.py`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_MODEL = "gpt-5.4-mini"
PLANNER_MODEL = "gpt-5.4-mini"
# The models a user may pick in /settings when USE_MANY_MODELS is true.
SELECTABLE_MODELS = ["gpt-5.4-mini", "gpt-5.5", "deepseek-v4-flash", "gemini-3.5-flash", "grok-4.3"]
MODEL_LABELS = {
    "gpt-5.4-mini": "GPT 5.4 mini",
    "gpt-5.5": "GPT 5.5",
    "deepseek-v4-flash": "DeepSeek V4 Flash",
    "gemini-3.5-flash": "Gemini 3.5 Flash",
    "grok-4.3": "Grok 4.3",
}

INITIAL_BALANCE = "10000"
SPREAD = "0.002"
MAX_TURNS = 20  # lower = fewer tokens per run; a run that needs more turns fails with max_turns
MAX_FOLLOWUP_RESEARCH = 1
MAX_TRADES_PER_RUN = 10
MAX_STRATEGY_CHARS = 4000
MAX_RATIONALE_CHARS = 1000
MAX_QUANTITY = 1_000_000
MIN_SCHEDULE_MINUTES = 15
DEFAULT_TIMEZONE = "America/New_York"
LOG_TTL_DAYS = 14

# Time budget for one run. Lambda stops at 900 s; everything below fits inside it,
# leaving the Planner time to save a final status even when a step times out.
PLANNER_FOCUS_TIMEOUT_S = 45
RESEARCHER_AGENT_TIMEOUT_S = 170  # the Researcher Lambda itself has 240 s
RESEARCHER_LAMBDA_TIMEOUT_S = 240
TRADER_AGENT_TIMEOUT_S = 480  # includes up to two follow-up research calls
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


@dataclass(frozen=True)
class Settings:
    region: str = "us-east-1"
    local_mode: bool = False
    run_every_n_minutes: int = 60
    run_even_when_market_is_closed: bool = False
    use_many_models: bool = False
    daily_run_cap: int = 24
    api_requests_per_minute: int = 120  # per signed-in user; 0 turns the limit off
    accounts_table: str = "pm-accounts"
    trades_table: str = "pm-trades"
    history_table: str = "pm-history"
    strategies_table: str = "pm-strategies"
    runs_table: str = "pm-runs"
    logs_table: str = "pm-logs"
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

    @property
    def allowed_models(self) -> list[str]:
        return SELECTABLE_MODELS if self.use_many_models else [DEFAULT_MODEL]


def user_models(account: dict[str, Any], settings: Settings) -> tuple[str, str]:
    """Return (trader_model, researcher_model) for an account.

    Each role has its own setting. An older account may only have the single "model"
    field, which then applies to both roles. Anything not allowed falls back to the default.
    """
    legacy = account.get("model")

    def pick(value: Any) -> str:
        chosen = value or legacy or DEFAULT_MODEL
        return chosen if chosen in settings.allowed_models else DEFAULT_MODEL

    return pick(account.get("trader_model")), pick(account.get("researcher_model"))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    load_dotenv_if_local()
    return Settings(
        region=os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1")),
        local_mode=_bool("LOCAL_MODE", False),
        run_every_n_minutes=max(MIN_SCHEDULE_MINUTES, _int("RUN_EVERY_N_MINUTES", 60)),
        run_even_when_market_is_closed=_bool("RUN_EVEN_WHEN_MARKET_IS_CLOSED", False),
        use_many_models=_bool("USE_MANY_MODELS", False),
        daily_run_cap=_int("DAILY_RUN_CAP", 24),
        api_requests_per_minute=_int("API_REQUESTS_PER_MINUTE", 120),
        accounts_table=os.getenv("ACCOUNTS_TABLE", "pm-accounts"),
        trades_table=os.getenv("TRADES_TABLE", "pm-trades"),
        history_table=os.getenv("HISTORY_TABLE", "pm-history"),
        strategies_table=os.getenv("STRATEGIES_TABLE", "pm-strategies"),
        runs_table=os.getenv("RUNS_TABLE", "pm-runs"),
        logs_table=os.getenv("LOGS_TABLE", "pm-logs"),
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
    )

"""Test setup: AWS, Clerk, LLMs and market data are all mocked. No real keys are needed."""

from __future__ import annotations

import os

# Set before any backend module reads settings.
for key in (
    "OPENAI_API_KEY",
    "TAVILY_API_KEY",
    "MASSIVE_API_KEY",
    "PUSHOVER_TOKEN",
    "CLERK_SECRET_KEY",
    "SECRET_NAMES",
    "SECRETS_PATH",
    "AWS_ENDPOINT_URL",
    "AWS_PROFILE",
    "BEDROCK_AWS_PROFILE",
    "BEDROCK_REGION",
    "PREMIUM_USER_EMAILS",
):
    os.environ.pop(key, None)
os.environ.update(
    {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "CLERK_ISSUER": "https://clerk.test.example",
        "CLERK_AUDIENCE": "portfolio-manager-api",
        "CLERK_AUTHORIZED_PARTIES": "https://app.example.com,http://localhost:5173",
        "PLANNER_FUNCTION": "arn:aws:lambda:us-east-1:123456789012:function:planner",
        "SCHEDULER_ROLE_ARN": "arn:aws:iam::123456789012:role/scheduler",
        "SCHEDULE_DLQ_ARN": "arn:aws:sqs:us-east-1:123456789012:dlq",
        "DAILY_RUN_CAP": "5",
        "USE_MANY_MODELS": "false",  # a local .env may turn it on; the tests expect the default
    }
)

from collections.abc import Iterator  # noqa: E402

import boto3  # noqa: E402
import pytest  # noqa: E402
from moto import mock_aws  # noqa: E402

from backend.shared import secrets  # noqa: E402
from backend.shared.config import get_settings  # noqa: E402
from backend.shared.db import Repository  # noqa: E402
from backend.shared.local_infra import create_bucket, create_tables  # noqa: E402
from backend.shared.market_data import PriceService, set_price_service  # noqa: E402


class FixedPrices(PriceService):
    """Deterministic prices for tests."""

    def __init__(self, prices: dict[str, str] | None = None, source: str = "simulator"):
        super().__init__(source=source)  # type: ignore[arg-type]
        from decimal import Decimal

        self.prices = {k: Decimal(v) for k, v in (prices or {"AAPL": "100", "MSFT": "200", "SPY": "500"}).items()}

    def get_price(self, raw_symbol: str):  # type: ignore[no-untyped-def]
        from backend.shared.market_data import PriceUnavailable
        from backend.shared.symbols import normalize_symbol

        symbol = normalize_symbol(raw_symbol)
        if symbol not in self.prices:
            raise PriceUnavailable(f"No real price is available for {symbol}; do not trade it now.")
        return self.prices[symbol]


@pytest.fixture(autouse=True, scope="session")
def _no_trace_export() -> None:
    """Tests never send traces to OpenAI."""
    from agents import set_trace_processors

    set_trace_processors([])


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    secrets.reset_cache()
    yield
    secrets.reset_cache()


@pytest.fixture
def aws() -> Iterator[None]:
    with mock_aws():
        settings = get_settings()
        create_tables(settings, boto3.client("dynamodb", region_name="us-east-1"))
        create_bucket(settings, boto3.client("s3", region_name="us-east-1"))
        yield


@pytest.fixture
def repo(aws: None) -> Repository:
    return Repository()


@pytest.fixture
def prices() -> Iterator[FixedPrices]:
    p = FixedPrices()
    set_price_service(p)
    yield p
    set_price_service(None)


@pytest.fixture
def onboarded(repo: Repository) -> str:
    user_id = "user_alice"
    repo.ensure_account(user_id)
    repo.onboard(user_id, "patience", "Buy quality companies.")
    return user_id

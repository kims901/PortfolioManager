"""FastAPI dependencies. Tests replace these with app.dependency_overrides."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache

from fastapi import Depends, Header, HTTPException, Request

from backend.shared.auth import AuthError, Principal, TokenVerifier
from backend.shared.clerk import ClerkClient
from backend.shared.config import Settings, get_settings
from backend.shared.db import Repository
from backend.shared.limits import RateLimiter
from backend.shared.market_data import PriceService, get_price_service
from backend.shared.memory_store import MemoryStore
from backend.shared.observability import setup_logging, user_ref
from backend.shared.schedules import ScheduleManager
from backend.shared.strategy_guard import GuardVerdict, check_strategy

log = setup_logging()


@lru_cache(maxsize=1)
def _repo() -> Repository:
    return Repository()


def get_repo() -> Repository:
    return _repo()


def get_app_settings() -> Settings:
    return get_settings()


@lru_cache(maxsize=1)
def _verifier() -> TokenVerifier:
    return TokenVerifier(get_settings())


def get_verifier() -> TokenVerifier:
    return _verifier()


def get_prices() -> PriceService:
    # The cache follows the dashboard's refresh interval, so each poll gets prices at most that old
    # and open tabs or users holding the same symbol share one Massive call per container.
    return get_price_service(cache_seconds=get_settings().dashboard_refresh_seconds)


def get_strategy_guard() -> Callable[[str], GuardVerdict]:
    """Checks a user-written strategy before it is saved (tests replace it)."""
    return check_strategy


def get_schedules() -> ScheduleManager:
    return ScheduleManager()


def get_memory(repo: Repository = Depends(get_repo)) -> MemoryStore:
    return MemoryStore(repo)


def get_clerk() -> ClerkClient:
    return ClerkClient()


def get_limiter(repo: Repository = Depends(get_repo)) -> RateLimiter:
    return RateLimiter(repo)


def current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    verifier: TokenVerifier = Depends(get_verifier),
    limiter: RateLimiter = Depends(get_limiter),
    settings: Settings = Depends(get_app_settings),
) -> Principal:
    """The user ID comes only from the verified token, never from the request body or path.

    Every signed-in request also counts against the user's per-minute request limit
    (429 with Retry-After when it is used up).
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sign in required")
    try:
        user = verifier.verify(authorization.split(" ", 1)[1].strip())
    except AuthError as e:
        log.warning("sign-in rejected", extra={"reason": str(e)})
        raise HTTPException(status_code=401, detail="Sign in required") from e
    request.state.user_ref = user_ref(user.user_id)
    limiter.requests(user.user_id, settings.api_requests_per_minute)
    return user

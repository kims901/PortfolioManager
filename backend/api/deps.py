"""FastAPI dependencies. Tests replace these with app.dependency_overrides."""

from __future__ import annotations

from functools import lru_cache

from fastapi import Depends, Header, HTTPException

from backend.shared.auth import AuthError, Principal, TokenVerifier
from backend.shared.clerk import ClerkClient
from backend.shared.config import Settings, get_settings
from backend.shared.db import Repository
from backend.shared.limits import RateLimiter
from backend.shared.market_data import PriceService, get_price_service
from backend.shared.memory_store import MemoryStore
from backend.shared.schedules import ScheduleManager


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
    return get_price_service()


def get_schedules() -> ScheduleManager:
    return ScheduleManager()


def get_memory(repo: Repository = Depends(get_repo)) -> MemoryStore:
    return MemoryStore(repo)


def get_clerk() -> ClerkClient:
    return ClerkClient()


def get_limiter(repo: Repository = Depends(get_repo)) -> RateLimiter:
    return RateLimiter(repo)


def current_user(
    authorization: str | None = Header(default=None),
    verifier: TokenVerifier = Depends(get_verifier),
) -> Principal:
    """The user ID comes only from the verified token, never from the request body or path."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sign in required")
    try:
        return verifier.verify(authorization.split(" ", 1)[1].strip())
    except AuthError as e:
        raise HTTPException(status_code=401, detail="Sign in required") from e

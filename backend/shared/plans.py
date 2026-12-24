"""Premium users: who may pick the premium-only models and any model on a schedule.

The list is one Parameter Store parameter, SECRETS_PATH/PREMIUM_USER_EMAILS (in AWS
/portfolio-manager/secrets/PREMIUM_USER_EMAILS), holding comma-separated email addresses. It is
read when needed and cached for PREMIUM_CACHE_SECONDS, so adding or removing an address takes
effect within a minute, with no deploy or restart. The deploy creates it once (from the
PREMIUM_USER_EMAILS GitHub secret, if set) and never overwrites it, and the addresses never go
into git. Locally the list is PREMIUM_USER_EMAILS in `.env`.

A user is premium when the verified email in their Clerk token is on the list. The API saves a
SHA-256 hash of that email on the account whenever the user saves model choices, a schedule or
starts a run, so the Planner can check scheduled runs without storing the address itself.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from typing import Any

from backend.shared.auth import Principal
from backend.shared.config import get_settings
from backend.shared.observability import log

PARAMETER_NAME = "PREMIUM_USER_EMAILS"
PREMIUM_CACHE_SECONDS = 60

_lock = threading.Lock()
_cache: tuple[float, frozenset[str]] | None = None


def email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def _read_list() -> str:
    settings = get_settings()
    if not settings.secrets_path:
        return os.getenv(PARAMETER_NAME, "")
    import boto3

    name = f"{settings.secrets_path}/{PARAMETER_NAME}"
    resp = boto3.client("ssm", region_name=settings.region).get_parameters(Names=[name], WithDecryption=True)
    params = resp.get("Parameters") or []
    return str(params[0].get("Value", "")) if params else ""


def premium_hashes() -> frozenset[str]:
    """Hashes of the listed emails, read at most once a minute per container."""
    global _cache
    with _lock:
        now = time.monotonic()
        if _cache is not None and now - _cache[0] < PREMIUM_CACHE_SECONDS:
            return _cache[1]
        try:
            raw = _read_list()
        except Exception as e:  # noqa: BLE001  keep the last known list if Parameter Store is unreachable
            log.warning("premium list unavailable", extra={"error_type": type(e).__name__})
            return _cache[1] if _cache is not None else frozenset()
        hashes = frozenset(email_hash(e) for e in raw.split(",") if e.strip())
        _cache = (now, hashes)
        return hashes


def reset_cache() -> None:
    """For tests."""
    global _cache
    with _lock:
        _cache = None


def principal_email_hash(user: Principal) -> str | None:
    """The hash of the user's email, only when Clerk says it is verified."""
    return email_hash(user.email) if user.email and user.email_verified else None


def is_premium(user: Principal | None = None, account: dict[str, Any] | None = None) -> bool:
    """From the signed-in user's token when there is one, otherwise from the saved hash."""
    h = principal_email_hash(user) if user is not None else (account or {}).get("email_hash")
    return bool(h) and h in premium_hashes()

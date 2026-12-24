"""Premium users: who may pick the premium-only models and any model on a schedule.

The list is PREMIUM_USER_EMAILS: comma-separated email addresses, kept with the API keys
(a GitHub secret written to Parameter Store; `.env` locally), so addresses never go into git.
A user is premium when the verified email in their Clerk token is on the list. The API saves a
SHA-256 hash of that email on the account whenever the user saves model choices, a schedule or
starts a run, so the Planner can check scheduled runs without storing the address itself.
"""

from __future__ import annotations

import hashlib
from typing import Any

from backend.shared.auth import Principal
from backend.shared.secrets import get_secret


def email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def premium_hashes() -> set[str]:
    return {email_hash(e) for e in get_secret("PREMIUM_USER_EMAILS").split(",") if e.strip()}


def principal_email_hash(user: Principal) -> str | None:
    """The hash of the user's email, only when Clerk says it is verified."""
    return email_hash(user.email) if user.email and user.email_verified else None


def is_premium(user: Principal | None = None, account: dict[str, Any] | None = None) -> bool:
    """From the signed-in user's token when there is one, otherwise from the saved hash."""
    h = principal_email_hash(user) if user is not None else (account or {}).get("email_hash")
    return bool(h) and h in premium_hashes()

"""Premium users: who may pick the premium-only models and any model on a schedule.

A user is premium when their Clerk user has `"premium": true` in its public metadata (set in
the Clerk dashboard: Users, the user, Metadata, Public). Public metadata can only be changed
from the dashboard or with the Clerk secret key, never by the user.

- Signed-in requests read it from the verified session token: the Clerk JWT template carries a
  `premium` claim (scripts/configure_clerk.py sets it). Tokens last 60 seconds, so a change
  applies within about a minute, with no deploy, restart or new sign-in.
- Runs (scheduled or Run now) have no token, so the Planner asks Clerk's Backend API once per
  run. If Clerk can't be reached the run continues as a standard user (never the other way).
"""

from __future__ import annotations

from typing import Any

from backend.shared.auth import Principal
from backend.shared.observability import log

METADATA_KEY = "premium"


def premium_from_claims(claims: dict[str, Any]) -> bool:
    value = claims.get(METADATA_KEY)
    return value is True or str(value).strip().lower() == "true"


def premium_from_metadata(public_metadata: Any) -> bool:
    return isinstance(public_metadata, dict) and premium_from_claims(public_metadata)


def is_premium(user: Principal) -> bool:
    return user.premium


def premium_status_for_run(user_id: str, clerk: Any = None) -> bool | None:
    """For the Planner, which has no session token. None means Clerk couldn't say."""
    from backend.shared.clerk import ClerkClient

    result: bool | None = (clerk or ClerkClient()).premium(user_id)
    if result is None:
        log.warning("premium status unavailable; running as a standard user", extra={"stage": "models"})
    return result


def premium_for_run(user_id: str, clerk: Any = None) -> bool:
    """Like premium_status_for_run, but an unknown status counts as standard."""
    return premium_status_for_run(user_id, clerk) is True

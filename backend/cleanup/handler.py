"""Daily cleanup Lambda: removes data for users who no longer exist in Clerk.

A user is deleted only when Clerk clearly answers that the user is gone
(404 with code resource_not_found). Any error, timeout or unexpected answer
means "unknown", and nothing is deleted for that user.
"""

from __future__ import annotations

from typing import Any

from backend.shared.clerk import ClerkClient, UserStatus
from backend.shared.db import Repository
from backend.shared.memory_store import MemoryStore
from backend.shared.observability import setup_logging, user_ref
from backend.shared.schedules import ScheduleManager

log = setup_logging()


def cleanup(repo: Repository, clerk: ClerkClient, schedules: Any, memory: Any) -> dict[str, int]:
    checked = deleted = unknown = 0
    for user_id in repo.all_user_ids():
        checked += 1
        status = clerk.user_status(user_id)
        if status is UserStatus.GONE:
            schedules.delete(user_id)
            memory.delete_all(user_id)
            repo.delete_user(user_id)
            deleted += 1
            log.info("deleted data for removed user", extra={"user": user_ref(user_id)})
        elif status is UserStatus.UNKNOWN:
            unknown += 1
    log.info("cleanup finished", extra={"status": f"checked={checked} deleted={deleted} unknown={unknown}"})
    return {"checked": checked, "deleted": deleted, "unknown": unknown}


def handler(_event: dict[str, Any], _context: Any = None) -> dict[str, int]:
    repo = Repository()
    return cleanup(repo, ClerkClient(), ScheduleManager(), MemoryStore(repo))

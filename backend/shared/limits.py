"""Per-user locks and rate limits, stored in the DynamoDB limits table.

Three layers limit the API (see docs/ARCHITECTURE.md, "Rate limits"):
AWS WAF limits requests per IP address at CloudFront, API Gateway throttling limits the
whole API and each costly route, and these per-user limits stop one signed-in user from
using up the shared budget or running up cost. ``requests`` counts every authenticated
API call; the named limits below cover the actions that start work or change data.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from botocore.exceptions import ClientError

from backend.shared.db import Repository

RUN_LOCK_SECONDS = 15 * 60
MEMORY_LOCK_SECONDS = 5 * 60

# name -> (limit, window seconds)
RATE_LIMITS: dict[str, tuple[int, int]] = {
    "run_now": (6, 3600),
    "schedule_change": (30, 3600),
    "reset": (5, 86400),
    "settings_change": (60, 3600),
}
API_WINDOW_SECONDS = 60


class LimitExceeded(Exception):
    def __init__(self, message: str, retry_after: int = 60, name: str = ""):
        super().__init__(message)
        self.retry_after = retry_after
        self.name = name


def _conditional_failed(e: ClientError) -> bool:
    return e.response["Error"]["Code"] == "ConditionalCheckFailedException"


class Locks:
    def __init__(self, repo: Repository):
        self.table = repo.limits

    def acquire(self, user_id: str, name: str, owner: str, seconds: int) -> bool:
        """Take the lock unless someone else holds an unexpired one."""
        now = int(time.time())
        try:
            self.table.put_item(
                Item={
                    "user_id": user_id,
                    "key": f"lock#{name}",
                    "owner": owner,
                    "expires": now + seconds,
                    "ttl": now + seconds + 3600,
                },
                ConditionExpression="attribute_not_exists(user_id) OR expires < :now",
                ExpressionAttributeValues={":now": now},
            )
            return True
        except ClientError as e:
            if _conditional_failed(e):
                return False
            raise

    def release(self, user_id: str, name: str, owner: str) -> None:
        try:
            self.table.delete_item(
                Key={"user_id": user_id, "key": f"lock#{name}"},
                ConditionExpression="#o = :owner",
                ExpressionAttributeNames={"#o": "owner"},
                ExpressionAttributeValues={":owner": owner},
            )
        except ClientError as e:
            if not _conditional_failed(e):
                raise

    def holder(self, user_id: str, name: str) -> str | None:
        item: dict[str, Any] | None = self.table.get_item(
            Key={"user_id": user_id, "key": f"lock#{name}"}, ConsistentRead=True
        ).get("Item")
        if not item or int(item["expires"]) < int(time.time()):
            return None
        return str(item["owner"])


class RateLimiter:
    def __init__(self, repo: Repository):
        self.table = repo.limits

    def _hit(self, user_id: str, key: str, limit: int, ttl: int) -> None:
        try:
            self.table.update_item(
                Key={"user_id": user_id, "key": key},
                UpdateExpression="SET #n = if_not_exists(#n, :zero) + :one, #t = :ttl",
                ConditionExpression="attribute_not_exists(#n) OR #n < :limit",
                ExpressionAttributeNames={"#n": "n", "#t": "ttl"},
                ExpressionAttributeValues={":zero": 0, ":one": 1, ":limit": limit, ":ttl": ttl},
            )
        except ClientError as e:
            if _conditional_failed(e):
                raise LimitExceeded("Rate limit reached. Please try again later.") from e
            raise

    def check(self, user_id: str, name: str) -> None:
        limit, window = RATE_LIMITS[name]
        now = int(time.time())
        bucket = now // window
        retry = window - (now % window)
        try:
            self._hit(user_id, f"rate#{name}#{bucket}", limit, now + window + 3600)
        except LimitExceeded as e:
            raise LimitExceeded(str(e), retry_after=retry, name=name) from e

    def requests(self, user_id: str, per_minute: int) -> None:
        """Count one API request against the user's per-minute budget. 0 turns it off."""
        if per_minute <= 0:
            return
        now = int(time.time())
        bucket = now // API_WINDOW_SECONDS
        try:
            self._hit(user_id, f"api#{bucket}", per_minute, now + API_WINDOW_SECONDS + 300)
        except LimitExceeded as e:
            raise LimitExceeded(
                "Too many requests. Please wait a moment and try again.",
                retry_after=API_WINDOW_SECONDS - (now % API_WINDOW_SECONDS),
                name="requests",
            ) from e

    def daily_runs(self, user_id: str, cap: int) -> None:
        """Count one agent run against today's (UTC) cap."""
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        try:
            self._hit(user_id, f"runs#{day}", cap, int(time.time()) + 2 * 86400)
        except LimitExceeded as e:
            raise LimitExceeded(f"Daily limit of {cap} agent runs reached.", name="daily_runs") from e

    def runs_today(self, user_id: str) -> int:
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        item = self.table.get_item(Key={"user_id": user_id, "key": f"runs#{day}"}).get("Item")
        return int(str(item["n"])) if item else 0

"""Per-user schedules in EventBridge Scheduler.

CloudFormation creates the schedule group, the role the scheduler uses to call
the Planner, and the dead-letter queue. The API Lambda creates one schedule per
user in that group. The schedule sends the Planner only the user ID and trigger.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import boto3
from botocore.exceptions import ClientError
from pydantic import BaseModel, Field, field_validator, model_validator

from backend.shared.config import DEFAULT_TIMEZONE, MIN_SCHEDULE_MINUTES, Settings, get_settings
from backend.shared.money import iso, parse_iso, utc_now

PRESETS: list[dict[str, Any]] = [
    {"id": "every_15", "label": "Every 15 minutes", "kind": "interval", "minutes": 15},
    {"id": "every_30", "label": "Every 30 minutes", "kind": "interval", "minutes": 30},
    {"id": "every_60", "label": "Every hour", "kind": "interval", "minutes": 60},
    {"id": "every_120", "label": "Every 2 hours", "kind": "interval", "minutes": 120},
    {
        "id": "market_hourly",
        "label": "Hourly on weekdays, 10:00 to 15:00",
        "kind": "cron",
        "cron": "0 10-15 ? * MON-FRI *",
    },
    {"id": "daily_open", "label": "Once a day at 9:45 on weekdays", "kind": "cron", "cron": "45 9 ? * MON-FRI *"},
]

_FIELD = re.compile(r"^[0-9A-Za-z*?,/#L\-]+$")


class ScheduleError(ValueError):
    pass


def _expand(field: str, low: int, high: int) -> set[int]:
    """Expand one numeric cron field (minutes or hours) to the values it allows."""
    values: set[int] = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            if not step_s.isdigit() or int(step_s) < 1:
                raise ScheduleError(f"bad step in '{field}'")
            step = int(step_s)
        if part in ("*", ""):
            start, end = low, high
        elif "-" in part:
            a, b = part.split("-", 1)
            if not (a.isdigit() and b.isdigit()):
                raise ScheduleError(f"bad range in '{field}'")
            start, end = int(a), int(b)
        elif part.isdigit():
            start = int(part)
            end = high if step > 1 else start
        else:
            raise ScheduleError(f"bad value '{part}'")
        if start < low or end > high or start > end:
            raise ScheduleError(f"'{field}' is out of range {low}-{high}")
        values.update(range(start, end + 1, step))
    return values


def min_cron_gap_minutes(cron: str) -> int:
    """Smallest gap between two runs, from the minute and hour fields."""
    fields = cron.split()
    minutes = sorted(_expand(fields[0], 0, 59))
    hours = sorted(_expand(fields[1], 0, 23))
    times = sorted(h * 60 + m for h in hours for m in minutes)
    if len(times) == 1:
        return 24 * 60
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    gaps.append(times[0] + 24 * 60 - times[-1])
    return min(gaps)


def validate_cron(cron: str) -> str:
    cron = " ".join(cron.split())
    fields = cron.split(" ")
    if len(fields) != 6:
        raise ScheduleError("Use 6 fields: minute hour day-of-month month day-of-week year")
    if any(not _FIELD.match(f) for f in fields):
        raise ScheduleError("The cron expression has characters EventBridge does not accept")
    if "?" not in (fields[2], fields[4]):
        raise ScheduleError("Put '?' in either day-of-month or day-of-week")
    if min_cron_gap_minutes(cron) < MIN_SCHEDULE_MINUTES:
        raise ScheduleError(f"Runs must be at least {MIN_SCHEDULE_MINUTES} minutes apart")
    return cron


class ScheduleConfig(BaseModel):
    enabled: bool = False
    kind: Literal["interval", "cron"] = "interval"
    minutes: int | None = 60
    cron: str | None = None
    timezone: str = DEFAULT_TIMEZONE
    updated_at: str | None = None
    # Models for scheduled runs; the API checks them against what the user may pick.
    planner_model: str | None = Field(default=None, max_length=64)
    trader_model: str | None = Field(default=None, max_length=64)
    researcher_model: str | None = Field(default=None, max_length=64)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError("unknown time zone") from e
        return v

    @model_validator(mode="after")
    def _check(self) -> ScheduleConfig:
        if self.kind == "interval":
            if self.minutes is None or self.minutes < MIN_SCHEDULE_MINUTES or self.minutes > 7 * 24 * 60:
                raise ValueError(f"Interval must be between {MIN_SCHEDULE_MINUTES} minutes and 7 days")
            self.cron = None
        else:
            if not self.cron:
                raise ValueError("cron expression is required")
            try:
                self.cron = validate_cron(self.cron)
            except ScheduleError as e:
                raise ValueError(str(e)) from e
            self.minutes = None
        return self

    def expression(self) -> str:
        if self.kind == "interval":
            assert self.minutes is not None
            return f"rate({self.minutes} minutes)"
        return f"cron({self.cron})"

    def next_run(self, now: datetime | None = None) -> str | None:
        if not self.enabled:
            return None
        now = now or utc_now()
        if self.kind == "interval" and self.minutes:
            start = parse_iso(self.updated_at) if self.updated_at else now
            step = timedelta(minutes=self.minutes)
            n = max(1, int((now - start) / step) + 1)
            return iso(start + n * step)
        assert self.cron
        return _next_cron(self.cron, self.timezone, now)


def _matches(value: int, field: str, low: int, high: int) -> bool:
    if field == "?":
        return True
    try:
        return value in _expand(field, low, high)
    except ScheduleError:
        return False


_DOW = {"SUN": 1, "MON": 2, "TUE": 3, "WED": 4, "THU": 5, "FRI": 6, "SAT": 7}


def _next_cron(cron: str, tz: str, now: datetime) -> str | None:
    """Best-effort next run (for display only). Supports numbers, ranges, lists, steps and day names."""
    minute, hour, dom, month, dow, _year = cron.split()
    for name, num in _DOW.items():
        dow = dow.replace(name, str(num))
    zone = ZoneInfo(tz)
    t = now.astimezone(zone).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(8 * 24 * 60):
        aws_dow = (t.isoweekday() % 7) + 1  # AWS: 1 = Sunday
        if (
            _matches(t.minute, minute, 0, 59)
            and _matches(t.hour, hour, 0, 23)
            and _matches(t.day, dom, 1, 31)
            and _matches(t.month, month, 1, 12)
            and _matches(aws_dow, dow, 1, 7)
        ):
            return iso(t)
        t += timedelta(minutes=1)
    return None


def schedule_name(user_id: str) -> str:
    safe = re.sub(r"[^0-9A-Za-z_.-]", "-", user_id)
    return f"u-{safe}"[:64]


class ScheduleManager:
    def __init__(self, settings: Settings | None = None, client: Any = None):
        self.settings = settings or get_settings()
        self.client = client or boto3.client("scheduler", region_name=self.settings.region)

    def _params(self, user_id: str, cfg: ScheduleConfig) -> dict[str, Any]:
        s = self.settings
        target: dict[str, Any] = {
            "Arn": s.planner_function,
            "RoleArn": s.scheduler_role_arn,
            "Input": json.dumps({"user_id": user_id, "trigger": "schedule"}),
            "RetryPolicy": {"MaximumRetryAttempts": 0, "MaximumEventAgeInSeconds": 600},
        }
        if s.schedule_dlq_arn:
            target["DeadLetterConfig"] = {"Arn": s.schedule_dlq_arn}
        return {
            "Name": schedule_name(user_id),
            "GroupName": s.schedule_group,
            "ScheduleExpression": cfg.expression(),
            "ScheduleExpressionTimezone": cfg.timezone,
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "State": "ENABLED" if cfg.enabled else "DISABLED",
            "Target": target,
            "ActionAfterCompletion": "NONE",
        }

    def upsert(self, user_id: str, cfg: ScheduleConfig) -> None:
        params = self._params(user_id, cfg)
        try:
            self.client.update_schedule(**params)
        except ClientError as e:
            if e.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            self.client.create_schedule(**params)

    def delete(self, user_id: str) -> None:
        try:
            self.client.delete_schedule(Name=schedule_name(user_id), GroupName=self.settings.schedule_group)
        except ClientError as e:
            if e.response["Error"]["Code"] != "ResourceNotFoundException":
                raise

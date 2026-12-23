"""Money and time helpers: Decimal for every amount, UTC for every timestamp."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

CENT = Decimal("0.01")
PRICE_PLACES = Decimal("0.0001")


def to_decimal(value: object) -> Decimal:
    """Convert to Decimal without going through binary floating point where possible."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError("booleans are not amounts")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    try:
        return Decimal(str(value))
    except InvalidOperation as e:
        raise ValueError(f"not a number: {value!r}") from e


def money(value: object) -> Decimal:
    """Round to cents (banker's rounding) for stored cash and totals."""
    return to_decimal(value).quantize(CENT, rounding=ROUND_HALF_EVEN)


def price(value: object) -> Decimal:
    """Round to four decimal places for stored per-share prices."""
    return to_decimal(value).quantize(PRICE_PLACES, rounding=ROUND_HALF_EVEN)


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime | None = None) -> str:
    """ISO-8601 UTC timestamp with a Z suffix, sortable as text."""
    dt = dt or utc_now()
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)

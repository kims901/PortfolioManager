"""US market hours from the NYSE exchange calendar, with holidays and early closes.

Any failure is treated as "closed" (the reference treated failures as open).
In simulator mode the market is treated as always open.
"""

from __future__ import annotations

import logging
from datetime import datetime
from functools import lru_cache

from backend.shared.money import utc_now

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _calendar():  # type: ignore[no-untyped-def]
    import exchange_calendars as xcals

    return xcals.get_calendar("XNYS")


def is_exchange_open(when: datetime | None = None) -> bool:
    """True only when the NYSE calendar says this minute is a trading minute."""
    try:
        import pandas as pd

        ts = pd.Timestamp(when or utc_now())
        ts = ts.tz_convert("UTC") if ts.tzinfo else ts.tz_localize("UTC")
        return bool(_calendar().is_open_on_minute(ts.floor("min")))
    except Exception as e:  # noqa: BLE001 - any calendar failure means closed
        log.warning("market calendar check failed, treating market as closed: %s", type(e).__name__)
        return False


def next_open(when: datetime | None = None) -> str | None:
    try:
        import pandas as pd

        ts = pd.Timestamp(when or utc_now())
        ts = ts.tz_convert("UTC") if ts.tzinfo else ts.tz_localize("UTC")
        return _calendar().next_open(ts.floor("min")).isoformat()
    except Exception:  # noqa: BLE001
        return None


def is_market_open(simulator: bool, when: datetime | None = None) -> bool:
    if simulator:
        return True
    return is_exchange_open(when)

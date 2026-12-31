"""Share prices from Massive (with MASSIVE_API_KEY) or the simulator (without it).

The source is chosen once per process and never mixed: if Massive is configured
and cannot give a real price, the symbol has no price and must not be traded.
Prices are cached briefly in memory to avoid hammering the data provider. The cache lives in
the process (one Lambda container), and only one request at a time fetches a given symbol, so
concurrent requests for it share one Massive call.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Literal

from backend.shared.money import price as to_price
from backend.shared.secrets import get_secret
from backend.shared.simulator import simulated_price
from backend.shared.symbols import normalize_symbol

Source = Literal["massive", "simulator"]
CACHE_SECONDS = 20.0  # agents; the API uses DASHBOARD_REFRESH_SECONDS (see get_price_service)


class PriceUnavailable(RuntimeError):
    """No real price could be found. The symbol must not be traded."""


def price_source() -> Source:
    return "massive" if get_secret("MASSIVE_API_KEY") else "simulator"


def _last_trade(client, symbol: str) -> float:  # type: ignore[no-untyped-def]
    return float(client.get_last_trade(symbol).price)


def _snapshot(client, symbol: str) -> float:  # type: ignore[no-untyped-def]
    snapshot = client.get_snapshot_ticker("stocks", symbol)
    return float(snapshot.min.close or snapshot.prev_day.close)


def _previous_close(client, symbol: str) -> float:  # type: ignore[no-untyped-def]
    return float(client.get_previous_close_agg(symbol)[0].close)


# Best price first, prior close last. Lower-tier plans reject the earlier calls,
# so the first tier that works is remembered and tried first next time.
PRICE_METHODS: list[Callable] = [_last_trade, _snapshot, _previous_close]


class PriceService:
    def __init__(
        self,
        source: Source | None = None,
        massive_client_factory: Callable | None = None,
        cache_seconds: float = CACHE_SECONDS,
    ):
        self.source: Source = source or price_source()
        self.cache_seconds = cache_seconds
        self._factory = massive_client_factory
        self._cache: dict[str, tuple[float, Decimal]] = {}
        self._lock = threading.Lock()
        self._symbol_locks: dict[str, threading.Lock] = {}
        self._tier = 0

    def _massive_client(self):  # type: ignore[no-untyped-def]
        if self._factory:
            return self._factory()
        from massive import RESTClient

        return RESTClient(get_secret("MASSIVE_API_KEY"))

    def _fetch_massive(self, symbol: str) -> Decimal:
        client = self._massive_client()
        for tier in range(self._tier, len(PRICE_METHODS)):
            try:
                value = PRICE_METHODS[tier](client, symbol)
            except Exception:  # noqa: BLE001,S112 - try the next tier
                continue
            if value and value > 0:
                self._tier = tier
                return to_price(value)
        raise PriceUnavailable(f"No real price is available for {symbol}; do not trade it now.")

    def _cached(self, symbol: str) -> Decimal | None:
        with self._lock:
            hit = self._cache.get(symbol)
        if hit and time.monotonic() - hit[0] < self.cache_seconds:
            return hit[1]
        return None

    def get_price(self, raw_symbol: str) -> Decimal:
        symbol = normalize_symbol(raw_symbol)
        if (value := self._cached(symbol)) is not None:
            return value
        with self._lock:
            symbol_lock = self._symbol_locks.setdefault(symbol, threading.Lock())
        # One fetch per symbol at a time: a request that waited here finds the price just fetched.
        with symbol_lock:
            if (value := self._cached(symbol)) is not None:
                return value
            fetched_at = time.monotonic()
            if self.source == "massive":
                value = self._fetch_massive(symbol)
            else:
                value = to_price(simulated_price(symbol))
                if value <= 0:
                    raise PriceUnavailable(f"No price for {symbol}")
            with self._lock:
                self._cache[symbol] = (fetched_at, value)
        return value


_service: PriceService | None = None


def get_price_service(cache_seconds: float | None = None) -> PriceService:
    """The process's price service. The API passes DASHBOARD_REFRESH_SECONDS so its cache follows
    the dashboard's refresh interval; agents keep the 20-second default."""
    global _service
    if _service is None:
        _service = PriceService()
    if cache_seconds is not None:
        _service.cache_seconds = cache_seconds
    return _service


def set_price_service(service: PriceService | None) -> None:
    """For tests and local mode."""
    global _service
    _service = service

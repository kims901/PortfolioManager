"""The dashboard's live refresh: a configurable interval, a matching price cache, nothing saved."""

from __future__ import annotations

import dataclasses
import json
import re
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from backend.api.app import app
from backend.api.deps import get_app_settings
from backend.shared import market_data
from backend.shared.config import (
    MAX_DASHBOARD_REFRESH_SECONDS,
    MIN_DASHBOARD_REFRESH_SECONDS,
    Settings,
    dashboard_refresh_seconds,
    get_settings,
)
from backend.shared.market_data import PriceService
from backend.tests.test_api import auth, client  # noqa: F401 - the client fixture

ROOT = Path(__file__).resolve().parents[2]


def counting_client(calls: list[str], delay: float = 0.0):  # type: ignore[no-untyped-def]
    def factory():  # type: ignore[no-untyped-def]
        def last_trade(symbol: str):  # type: ignore[no-untyped-def]
            calls.append(symbol)
            time.sleep(delay)
            return mock.Mock(price=123.45)

        fake = mock.Mock()
        fake.get_last_trade.side_effect = last_trade
        return fake

    return factory


def test_price_cache_follows_its_seconds(monkeypatch):
    calls: list[str] = []
    service = PriceService(source="massive", massive_client_factory=counting_client(calls), cache_seconds=30)
    now = [1000.0]
    monkeypatch.setattr(market_data.time, "monotonic", lambda: now[0])

    assert str(service.get_price("AAPL")) == "123.4500"
    now[0] += 29
    service.get_price("aapl")
    assert calls == ["AAPL"]  # still cached at 29 s
    now[0] += 2
    service.get_price("AAPL")
    assert calls == ["AAPL", "AAPL"]  # fetched again after 30 s


def test_concurrent_requests_share_one_massive_call():
    calls: list[str] = []
    service = PriceService(source="massive", massive_client_factory=counting_client(calls, delay=0.2), cache_seconds=30)
    threads = [threading.Thread(target=service.get_price, args=("MSFT",)) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == ["MSFT"]


def test_api_price_cache_uses_the_dashboard_interval(monkeypatch):
    from backend.api.deps import get_prices

    market_data.set_price_service(PriceService(source="simulator"))
    monkeypatch.setattr(
        "backend.api.deps.get_settings", lambda: dataclasses.replace(get_settings(), dashboard_refresh_seconds=45)
    )
    try:
        assert get_prices().cache_seconds == 45
        assert market_data.get_price_service().cache_seconds == 45  # same service in this process
    finally:
        market_data.set_price_service(None)
    assert PriceService(source="simulator").cache_seconds == market_data.CACHE_SECONDS == 20  # agents keep 20 s


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (30, 30),
        (1, MIN_DASHBOARD_REFRESH_SECONDS),
        (0, MIN_DASHBOARD_REFRESH_SECONDS),
        (10_000, MAX_DASHBOARD_REFRESH_SECONDS),
    ],
)
def test_refresh_seconds_is_kept_in_range(raw, expected):
    assert dashboard_refresh_seconds(raw) == expected


def test_refresh_seconds_reads_the_environment(monkeypatch):
    monkeypatch.setenv("DASHBOARD_REFRESH_SECONDS", "15")
    get_settings.cache_clear()
    try:
        assert get_settings().dashboard_refresh_seconds == 15
    finally:
        monkeypatch.delenv("DASHBOARD_REFRESH_SECONDS")
        get_settings.cache_clear()


def test_refresh_default_matches_every_config_file():
    default = next(f.default for f in dataclasses.fields(Settings) if f.name == "dashboard_refresh_seconds")
    assert default == 30
    assert json.loads((ROOT / "config/settings.json").read_text())["DASHBOARD_REFRESH_SECONDS"] == default
    assert f"DASHBOARD_REFRESH_SECONDS={default}\n" in (ROOT / ".env.example").read_text()
    infra = (ROOT / "infra/backend.yaml").read_text()
    assert re.search(
        rf"DashboardRefreshSeconds:\n\s+Type: Number\n\s+Default: {default}\n"
        rf"\s+MinValue: {MIN_DASHBOARD_REFRESH_SECONDS}\n\s+MaxValue: {MAX_DASHBOARD_REFRESH_SECONDS}\n",
        infra,
    )
    assert "DASHBOARD_REFRESH_SECONDS: !Ref DashboardRefreshSeconds" in infra
    deploy = (ROOT / ".github/workflows/_deploy.yml").read_text()
    assert "DashboardRefreshSeconds=${DASHBOARD_REFRESH_SECONDS}" in deploy


def test_polling_at_the_minimum_stays_under_the_rate_limit():
    hooks = (ROOT / "frontend/src/hooks.ts").read_text()
    match = re.search(r"export const TRADES_REFRESH_MS = ([\d_]+);", hooks)
    assert match
    trades_ms = int(match.group(1).replace("_", ""))
    idle = 60 // MIN_DASHBOARD_REFRESH_SECONDS + 60_000 // trades_ms  # portfolio + trades, no run active
    one_offs = 8
    limit = next(f.default for f in dataclasses.fields(Settings) if f.name == "api_requests_per_minute")
    assert idle == 8
    assert idle + one_offs <= limit


def test_portfolio_sends_the_interval_and_saves_nothing(client, repo, onboarded):  # noqa: F811
    settings = dataclasses.replace(get_settings(), dashboard_refresh_seconds=20)
    app.dependency_overrides[get_app_settings] = lambda: settings
    try:
        before = repo.value_history(onboarded)
        for _ in range(3):
            body = client.get("/api/portfolio", headers=auth(onboarded)).json()
        assert body["refresh_seconds"] == 20
        assert repo.value_history(onboarded) == before
    finally:
        app.dependency_overrides.pop(get_app_settings, None)

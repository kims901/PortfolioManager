"""One test for each problem in the reference that the spec says to fix."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal
from unittest import mock

import pytest
from mcp import Client

from backend.mcp_servers import accounts_server
from backend.mcp_servers.accounts_service import AccountsService
from backend.shared import market_hours
from backend.shared.db import Repository, _positions
from backend.shared.market_data import PriceService, PriceUnavailable
from backend.shared.money import iso, money
from backend.shared.portfolio import value_holdings
from backend.shared.symbols import InvalidSymbol, normalize_symbol


def _service(repo: Repository, prices: PriceService, user: str, run: str = "r-1") -> AccountsService:
    return AccountsService(repo, prices, user, run)


# 1. buy_shares/sell_shares returned text from a "-> float" tool: the trade was saved but reported as an error.
async def test_trade_tools_return_structured_results(repo, prices, onboarded):
    os.environ["PM_USER_ID"], os.environ["PM_RUN_ID"] = onboarded, "r-mcp"
    accounts_server._service = None
    try:
        async with Client(accounts_server.mcp) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert "name" not in tools["buy_shares"].input_schema["properties"]
            result = await client.call_tool("buy_shares", {"symbol": "aapl", "quantity": 3, "rationale": "Quality"})
            assert result.is_error is False
            assert result.structured_content["status"] == "executed"
            assert result.structured_content["symbol"] == "AAPL"
            sell = await client.call_tool("sell_shares", {"symbol": "AAPL", "quantity": 1, "rationale": "Trim"})
            assert sell.is_error is False and sell.structured_content["status"] == "executed"
    finally:
        accounts_server._service = None
    assert len(repo.list_trades(onboarded)) == 2


# 2. Negative quantities were accepted and created a short position.
@pytest.mark.parametrize("qty", [-5, 0, 2.5, True, "3"])
def test_trade_quantity_must_be_positive_whole_number(repo, prices, onboarded, qty):
    svc = _service(repo, prices, onboarded)
    for side in ("buy", "sell"):
        result = svc.trade(side, "AAPL", qty, "test")
        assert result.ok is False and result.status == "rejected"
    account = repo.get_account(onboarded)
    assert Decimal(account["balance"]) == Decimal("10000")
    assert _positions(account) == {}
    assert repo.list_trades(onboarded) == []


async def test_trade_tool_schema_requires_positive_quantity(aws):
    async with Client(accounts_server.mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        for name in ("buy_shares", "sell_shares"):
            q = tools[name].input_schema["properties"]["quantity"]
            assert q["type"] == "integer" and q["minimum"] == 1


# 3. If Massive failed, the code silently switched to simulated prices.
def test_massive_failure_never_falls_back_to_simulator(repo, onboarded):
    def broken_client():
        client = mock.Mock()
        client.get_last_trade.side_effect = RuntimeError("down")
        client.get_snapshot_ticker.side_effect = RuntimeError("down")
        client.get_previous_close_agg.side_effect = RuntimeError("down")
        return client

    live = PriceService(source="massive", massive_client_factory=broken_client)
    with pytest.raises(PriceUnavailable):
        live.get_price("AAPL")
    result = _service(repo, live, onboarded).trade("buy", "AAPL", 1, "test")
    assert result.status == "rejected" and "No real price" in result.message
    assert repo.list_trades(onboarded) == []


# 4. If the market status check failed, the reference assumed the market was open.
def test_market_status_failure_means_closed():
    market_hours._calendar.cache_clear()
    with mock.patch.object(market_hours, "_calendar", side_effect=RuntimeError("boom")):
        assert market_hours.is_exchange_open(datetime(2026, 12, 22, 16, 0, tzinfo=UTC)) is False
    market_hours._calendar.cache_clear()


def test_exchange_calendar_holidays_and_early_closes():
    assert market_hours.is_exchange_open(datetime(2026, 12, 22, 16, 0, tzinfo=UTC)) is True  # Tue 11:00 ET
    assert market_hours.is_exchange_open(datetime(2026, 12, 25, 16, 0, tzinfo=UTC)) is False  # Christmas
    assert market_hours.is_exchange_open(datetime(2026, 12, 26, 16, 0, tzinfo=UTC)) is False  # Saturday
    # Day after Thanksgiving closes at 13:00 ET: 12:30 ET open, 14:00 ET closed.
    assert market_hours.is_exchange_open(datetime(2026, 11, 27, 17, 30, tzinfo=UTC)) is True
    assert market_hours.is_exchange_open(datetime(2026, 11, 27, 19, 0, tzinfo=UTC)) is False
    assert market_hours.is_market_open(simulator=True, when=datetime(2026, 12, 25, 16, tzinfo=UTC)) is True


# 5. Reading an account also wrote a history point.
def test_reads_do_not_write(repo, prices, onboarded):
    before = len(repo.value_history(onboarded))
    svc = _service(repo, prices, onboarded)
    svc.balance()
    svc.holdings()
    svc.account_report()
    svc.strategy()
    value_holdings(repo.get_account(onboarded), prices)
    assert len(repo.value_history(onboarded)) == before
    svc.trade("buy", "AAPL", 1, "a reason")  # a trade saves exactly one value point
    assert len(repo.value_history(onboarded)) == before + 1


# 6. Trades loaded and saved the whole account, so simultaneous trades could be lost.
def test_simultaneous_trades_are_not_lost(repo, prices, onboarded):
    """Trade B lands between trade A's read and A's write. A's write must fail its version check,
    re-read and retry, so both trades count. (moto is not atomic across threads, so the race is
    staged deterministically instead of with threads; DynamoDB itself enforces the condition.)"""
    other = _service(Repository(), prices, onboarded, run="r-b")
    real = repo.client.transact_write_items
    calls = {"n": 0}

    def interleaved(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            assert other.trade("buy", "MSFT", 2, "trade B").status == "executed"
        return real(**kwargs)

    with mock.patch.object(repo.client, "transact_write_items", side_effect=interleaved):
        result = _service(repo, prices, onboarded, run="r-a").trade("buy", "AAPL", 3, "trade A")
    assert result.status == "executed"
    assert calls["n"] == 2  # A was retried after B changed the account
    account = repo.get_account(onboarded)
    positions = _positions(account)
    assert positions["AAPL"].quantity == 3 and positions["MSFT"].quantity == 2
    spent = money(3 * money(Decimal("100.2"))) + money(2 * money(Decimal("200.4")))
    assert Decimal(account["balance"]) == Decimal("10000") - spent
    assert len(repo.list_trades(onboarded)) == 2


def test_repeated_trade_is_idempotent(repo, prices, onboarded):
    svc = _service(repo, prices, onboarded)
    first = svc.trade("buy", "AAPL", 2, "same reason")
    second = svc.trade("buy", "AAPL", 2, "same reason")
    assert first.status == "executed" and second.status == "duplicate"
    assert _positions(repo.get_account(onboarded))["AAPL"].quantity == 2


# 7. Average cost counted shares already sold.
def test_average_cost_is_for_the_current_position(repo, prices, onboarded):
    svc = _service(repo, prices, onboarded)
    svc.trade("buy", "AAPL", 10, "first lot")
    prices.prices["AAPL"] = Decimal("120")
    svc.trade("sell", "AAPL", 10, "take profit")
    prices.prices["AAPL"] = Decimal("90")
    svc.trade("buy", "AAPL", 5, "buy back cheaper")
    pos = _positions(repo.get_account(onboarded))["AAPL"]
    assert pos.quantity == 5
    assert money(pos.avg_cost) == money(Decimal("90") * Decimal("1.002"))
    sell = [t for t in repo.list_trades(onboarded) if t["side"] == "sell"][0]
    assert Decimal(sell["realized_pnl"]) == money(10 * money(Decimal("120") * Decimal("0.998"))) - money(
        10 * money(Decimal("100.2"))
    )


# 8. The reference found the trader by parsing the trace ID; now it uses trace metadata.
def test_activity_tracer_uses_trace_metadata(repo):
    from agents import trace

    from backend.shared.observability import ActivityLogTracer

    tracer = ActivityLogTracer(repo)
    with trace("trade-run", metadata={"user_id": "user_meta", "run_id": "r-9"}) as t:
        tracer.on_trace_start(t)
    with trace("other", trace_id="trace_user0abcdefabcdefabcdefabcdefabcd") as t2:  # no metadata
        tracer.on_trace_start(t2)
    logs = repo.read_logs("user_meta")
    assert len(logs) == 1 and logs[0]["run_id"] == "r-9"
    assert repo.read_logs("user") == []


# 9. Normalize symbols, Decimal money, UTC timestamps.
def test_symbols_money_and_time_are_normalized(repo, prices, onboarded):
    assert normalize_symbol(" aapl ") == "AAPL"
    assert normalize_symbol("brk-b") == "BRK.B"
    with pytest.raises(InvalidSymbol):
        normalize_symbol("DROP TABLE")
    result = _service(repo, prices, onboarded).trade("buy", " msft ", 1, "normalize me")
    assert result.symbol == "MSFT"
    trade = repo.list_trades(onboarded)[0]
    assert isinstance(trade["price"], Decimal) and isinstance(trade["total"], Decimal)
    assert trade["timestamp"].endswith("Z") and iso().endswith("Z")
    assert isinstance(repo.get_account(onboarded)["balance"], Decimal)

"""Accounts MCP server (ported from the reference accounts_server.py).

Started by the Trader Lambda as a stdio subprocess with PM_USER_ID and PM_RUN_ID
in its environment. Tools return structured results. The trader's change_strategy tool is not
here: it runs in the Trader Lambda itself (agents/trader.py), which can call the guardrails.
"""

from __future__ import annotations

import os
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from backend.mcp_servers.accounts_service import AccountsService
from backend.shared.config import MAX_QUANTITY
from backend.shared.db import Repository
from backend.shared.market_data import get_price_service
from backend.shared.models import TradeResult

mcp = MCPServer("accounts_server")

Quantity = Annotated[int, Field(ge=1, le=MAX_QUANTITY, description="A positive whole number of shares")]

_service: AccountsService | None = None


def service() -> AccountsService:
    global _service
    if _service is None:
        _service = AccountsService(Repository(), get_price_service(), os.environ["PM_USER_ID"], os.environ["PM_RUN_ID"])
    return _service


@mcp.tool()
async def get_balance() -> str:
    """Get your cash balance in US dollars."""
    return service().balance()


@mcp.tool()
async def get_holdings() -> dict[str, int]:
    """Get your holdings: the number of shares held for each symbol."""
    return service().holdings()


@mcp.tool()
async def buy_shares(symbol: str, quantity: Quantity, rationale: str) -> TradeResult:
    """Buy shares of a stock or ETF (simulated; a 0.2% spread applies).

    Args:
        symbol: The ticker symbol
        quantity: A positive whole number of shares to buy
        rationale: Why you are buying and how it fits your strategy
    """
    return service().trade("buy", symbol, quantity, rationale)


@mcp.tool()
async def sell_shares(symbol: str, quantity: Quantity, rationale: str) -> TradeResult:
    """Sell shares you hold (simulated; a 0.2% spread applies).

    Args:
        symbol: The ticker symbol
        quantity: A positive whole number of shares to sell
        rationale: Why you are selling and how it fits your strategy
    """
    return service().trade("sell", symbol, quantity, rationale)


@mcp.resource("accounts://account")
async def read_account_resource() -> str:
    """Your account: cash, holdings with prices, and portfolio value."""
    return service().account_report()


@mcp.resource("accounts://strategy")
async def read_strategy_resource() -> str:
    """Your current investment strategy."""
    return service().strategy()


if __name__ == "__main__":
    mcp.run(transport="stdio")

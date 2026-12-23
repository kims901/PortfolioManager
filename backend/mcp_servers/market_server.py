"""Market Data MCP server for simulator mode (used when MASSIVE_API_KEY is not set)."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel

from backend.shared.market_data import PriceUnavailable, get_price_service
from backend.shared.symbols import InvalidSymbol, normalize_symbol

mcp = MCPServer("market_server")


class PriceResult(BaseModel):
    ok: bool
    symbol: str
    price: str | None = None
    source: str
    message: str = ""


@mcp.tool()
async def lookup_share_price(symbol: str) -> PriceResult:
    """This tool provides the current price of the given stock symbol.

    Args:
        symbol: the symbol of the stock
    """
    service = get_price_service()
    try:
        sym = normalize_symbol(symbol)
        return PriceResult(ok=True, symbol=sym, price=str(service.get_price(sym)), source=service.source)
    except (InvalidSymbol, PriceUnavailable) as e:
        return PriceResult(ok=False, symbol=symbol, source=service.source, message=str(e))


if __name__ == "__main__":
    mcp.run(transport="stdio")

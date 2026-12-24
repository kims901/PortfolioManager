"""Read-only portfolio valuation and the performance facts the trader learns from.

Nothing here writes to the database (in the reference, reading an account also
appended a history point). Portfolio value is saved explicitly after each trade
and once at the end of each run.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from backend.shared.config import starting_balance
from backend.shared.db import Repository, _positions
from backend.shared.market_data import PriceService, PriceUnavailable
from backend.shared.models import PerformanceFacts, PositionFacts
from backend.shared.money import money, parse_iso

HUNDRED = Decimal(100)


def _pct(value: Decimal, base: Decimal) -> str:
    if base == 0:
        return "0.00"
    return str(((value - base) / base * HUNDRED).quantize(Decimal("0.01")))


def value_holdings(account: dict[str, Any], prices: PriceService) -> dict[str, Any]:
    """Current holdings with price, market value and profit. Missing prices are reported, not guessed."""
    cash = Decimal(account["balance"])
    rows = []
    total = cash
    missing: list[str] = []
    for symbol, pos in sorted(_positions(account).items()):
        try:
            p = prices.get_price(symbol)
        except PriceUnavailable:
            p = None
            missing.append(symbol)
        avg = pos.avg_cost
        mv = money(p * pos.quantity) if p is not None else None
        if mv is not None:
            total += mv
        rows.append(
            {
                "symbol": symbol,
                "quantity": pos.quantity,
                "price": p,
                "avg_cost": money(avg),
                "cost": money(pos.cost),
                "market_value": mv,
                "unrealized_pnl": money(mv - pos.cost) if mv is not None else None,
            }
        )
    return {"cash": money(cash), "holdings": rows, "portfolio_value": money(total), "prices_unavailable": missing}


def portfolio_value(account: dict[str, Any], prices: PriceService) -> Decimal:
    return Decimal(value_holdings(account, prices)["portfolio_value"])


def performance_facts(repo: Repository, user_id: str, prices: PriceService, rationales: int = 10) -> PerformanceFacts:
    account = repo.get_account(user_id)
    start = starting_balance(account)
    valued = value_holdings(account, prices)
    trades = repo.list_trades(user_id)
    strategies = repo.strategy_history(user_id)

    realized_by_symbol: dict[str, Decimal] = {}
    sells = wins = 0
    for t in trades:
        if t["side"] == "sell":
            sells += 1
            r = Decimal(t.get("realized_pnl") or 0)
            realized_by_symbol[t["symbol"]] = realized_by_symbol.get(t["symbol"], Decimal(0)) + r
            if r > 0:
                wins += 1
        else:
            realized_by_symbol.setdefault(t["symbol"], Decimal(0))

    positions = [
        PositionFacts(
            symbol=h["symbol"],
            quantity=h["quantity"],
            avg_cost=str(h["avg_cost"]),
            price=str(h["price"]) if h["price"] is not None else None,
            market_value=str(h["market_value"]) if h["market_value"] is not None else None,
            unrealized_pnl=str(h["unrealized_pnl"]) if h["unrealized_pnl"] is not None else None,
            realized_pnl=str(money(realized_by_symbol.get(h["symbol"], Decimal(0)))),
        )
        for h in valued["holdings"]
    ]
    value = Decimal(valued["portfolio_value"])
    unrealized = sum(
        (Decimal(h["unrealized_pnl"]) for h in valued["holdings"] if h["unrealized_pnl"] is not None), Decimal(0)
    )
    since_change = None
    if strategies:
        last = strategies[-1]
        base = Decimal(last.get("portfolio_value") or start)
        since_change = _pct(value, base)

    recent = []
    for t in trades[-rationales:]:
        when = parse_iso(t["timestamp"]).strftime("%Y-%m-%d %H:%M UTC")
        line = f"{when} {t['side'].upper()} {t['quantity']} {t['symbol']} @ ${money(Decimal(t['price']))}"
        if t["side"] == "sell":
            line += f" (realized ${money(Decimal(t.get('realized_pnl') or 0))})"
        recent.append(f"{line}: {t['rationale']}")

    return PerformanceFacts(
        cash=str(valued["cash"]),
        starting_balance=str(start),
        portfolio_value=str(value),
        total_return_pct=_pct(value, start),
        return_since_strategy_change_pct=since_change,
        win_rate_pct=str((Decimal(wins) / sells * HUNDRED).quantize(Decimal("0.1"))) if sells else None,
        closed_trades=sells,
        realized_pnl_total=str(money(sum(realized_by_symbol.values(), Decimal(0)))),
        unrealized_pnl_total=str(money(unrealized)),
        positions=positions,
        realized_by_symbol={k: str(money(v)) for k, v in realized_by_symbol.items()},
        recent_rationales=recent,
        prices_unavailable=valued["prices_unavailable"],
    )


def facts_text(facts: PerformanceFacts) -> str:
    """Plain text for the prompt. Every number here was calculated in code."""
    lines = [
        f"Cash: ${facts.cash}",
        f"Portfolio value: ${facts.portfolio_value} (started at ${facts.starting_balance})",
        f"Total return: {facts.total_return_pct}%",
        f"Return since your last strategy change: "
        f"{facts.return_since_strategy_change_pct + '%' if facts.return_since_strategy_change_pct else 'n/a'}",
        f"Win rate on closed trades: {facts.win_rate_pct + '%' if facts.win_rate_pct else 'no closed trades yet'}"
        f" ({facts.closed_trades} sells)",
        f"Realized profit: ${facts.realized_pnl_total}; unrealized profit: ${facts.unrealized_pnl_total}",
        "Positions:" if facts.positions else "Positions: none",
    ]
    for p in facts.positions:
        lines.append(
            f"  {p.symbol}: {p.quantity} shares, avg cost ${p.avg_cost}, price "
            f"{'$' + p.price if p.price else 'unavailable'}, unrealized "
            f"{'$' + p.unrealized_pnl if p.unrealized_pnl else 'n/a'}, realized ${p.realized_pnl}"
        )
    closed = {k: v for k, v in facts.realized_by_symbol.items() if k not in {p.symbol for p in facts.positions}}
    if closed:
        lines.append(
            "Realized profit on symbols you no longer hold: " + ", ".join(f"{k} ${v}" for k, v in closed.items())
        )
    if facts.prices_unavailable:
        lines.append("No real price right now for: " + ", ".join(facts.prices_unavailable) + " (do not trade them)")
    if facts.recent_rationales:
        lines.append("Your recent trades and the rationale you gave:")
        lines.extend(f"  - {r}" for r in facts.recent_rationales)
    return "\n".join(lines)

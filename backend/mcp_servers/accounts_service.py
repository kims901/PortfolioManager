"""The Accounts tools' logic, separate from the MCP wiring so it can be tested directly.

The user ID and run ID are fixed by the Trader Lambda when it starts the server.
No tool takes a name or user argument, so the model can never choose whose
account it touches.

``change_strategy`` runs in the Trader Lambda's own process (``agents/trader.py``), not in the
MCP server, because it calls the strategy guardrails on Bedrock with the Lambda's role.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal

from backend.shared.config import MAX_QUANTITY, MAX_RATIONALE_CHARS, MAX_STRATEGY_CHARS
from backend.shared.db import DuplicateTrade, Repository, TradeRejected, _positions
from backend.shared.market_data import PriceService, PriceUnavailable
from backend.shared.models import StrategyChangeResult, TradeResult
from backend.shared.money import money
from backend.shared.portfolio import portfolio_value, value_holdings
from backend.shared.strategy_guard import GuardUnavailable, GuardVerdict, check_strategy
from backend.shared.symbols import InvalidSymbol, normalize_symbol


class AccountsService:
    def __init__(
        self,
        repo: Repository,
        prices: PriceService,
        user_id: str,
        run_id: str,
        guard: Callable[[str], GuardVerdict] = check_strategy,
    ):
        if not user_id or not run_id:
            raise ValueError("user and run must be set by the Lambda")
        self.repo = repo
        self.guard = guard  # strategy guardrails (shared/strategy_guard.py); tests pass a stub
        self.prices = prices
        self.user_id = user_id
        self.run_id = run_id

    # ---- reads (never write) ----

    def balance(self) -> str:
        return str(money(Decimal(self.repo.get_account(self.user_id)["balance"])))

    def holdings(self) -> dict[str, int]:
        return {s: p.quantity for s, p in _positions(self.repo.get_account(self.user_id)).items()}

    def account_report(self) -> str:
        account = self.repo.get_account(self.user_id)
        valued = value_holdings(account, self.prices)
        return json.dumps(
            {
                "cash": str(valued["cash"]),
                "portfolio_value": str(valued["portfolio_value"]),
                "holdings": [
                    {k: (str(v) if isinstance(v, Decimal) else v) for k, v in h.items()} for h in valued["holdings"]
                ],
                "prices_unavailable": valued["prices_unavailable"],
            }
        )

    def strategy(self) -> str:
        return str(self.repo.get_account(self.user_id).get("strategy") or "")

    # ---- trades ----

    def _validate(self, symbol: str, quantity: object, rationale: str) -> tuple[str, int, str] | TradeResult:
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            if isinstance(quantity, float) and quantity.is_integer():
                quantity = int(quantity)
            else:
                return TradeResult(ok=False, status="rejected", message="Quantity must be a whole number of shares.")
        if quantity <= 0:
            return TradeResult(ok=False, status="rejected", message="Quantity must be a positive whole number.")
        if quantity > MAX_QUANTITY:
            return TradeResult(ok=False, status="rejected", message=f"Quantity must be at most {MAX_QUANTITY}.")
        try:
            sym = normalize_symbol(symbol)
        except InvalidSymbol as e:
            return TradeResult(ok=False, status="rejected", message=str(e))
        rationale = (rationale or "").strip()
        if not rationale:
            return TradeResult(ok=False, status="rejected", message="A written rationale is required for every trade.")
        return sym, quantity, rationale[:MAX_RATIONALE_CHARS]

    def trade(self, side: str, symbol: str, quantity: object, rationale: str) -> TradeResult:
        checked = self._validate(symbol, quantity, rationale)
        if isinstance(checked, TradeResult):
            return checked
        sym, qty, why = checked
        try:
            market_price = self.prices.get_price(sym)
        except PriceUnavailable as e:
            return TradeResult(ok=False, status="rejected", message=str(e), symbol=sym, side=side)  # type: ignore[arg-type]
        try:
            trade, cash, held = self.repo.execute_trade(self.user_id, self.run_id, side, sym, qty, market_price, why)
        except DuplicateTrade:
            return TradeResult(
                ok=True,
                status="duplicate",
                message="This exact trade was already executed in this run; nothing new was done.",
                symbol=sym,
                side=side,  # type: ignore[arg-type]
                quantity=qty,
            )
        except TradeRejected as e:
            return TradeResult(ok=False, status="rejected", message=str(e), symbol=sym, side=side)  # type: ignore[arg-type]

        verb = "Bought" if side == "buy" else "Sold"
        self.repo.write_log(
            self.user_id, "account", f"{verb} {qty} {sym} @ ${trade.price}", run_id=self.run_id, agent="trader"
        )
        try:
            self.repo.record_value(
                self.user_id, portfolio_value(self.repo.get_account(self.user_id), self.prices), reason="trade"
            )
        except Exception:  # noqa: BLE001,S110 - the trade is saved; a missed chart point is harmless
            pass
        return TradeResult(
            ok=True,
            status="executed",
            message=f"{verb} {qty} {sym} at ${trade.price} per share (spread included).",
            symbol=sym,
            side=side,  # type: ignore[arg-type]
            quantity=qty,
            price=str(trade.price),
            total=str(trade.total),
            cash_balance=str(cash),
            holding_after=held,
        )

    def change_strategy(self, strategy: str, reason: str) -> StrategyChangeResult:
        strategy = (strategy or "").strip()
        reason = (reason or "").strip()
        if not strategy:
            return StrategyChangeResult(ok=False, message="The new strategy is empty.")
        if not reason:
            return StrategyChangeResult(ok=False, message="A short reason is required.")
        if len(strategy) > MAX_STRATEGY_CHARS:
            return StrategyChangeResult(ok=False, message=f"Keep the strategy under {MAX_STRATEGY_CHARS} characters.")
        # The trader's strategy goes into every later prompt, and research text could have steered it,
        # so it passes the same guardrails as a strategy the user writes. Fail closed: keep the old one.
        try:
            verdict = self.guard(strategy)
        except GuardUnavailable:
            self._refused("the guardrails couldn't check it just now")
            return StrategyChangeResult(
                ok=False,
                message="The new strategy couldn't be checked just now, so it wasn't saved. Keep the current strategy.",
            )
        if not verdict.allowed:
            self._refused("it didn't pass the guardrails")
            return StrategyChangeResult(
                ok=False, message=f"Strategy not changed. {verdict.user_message()} Keep the current strategy."
            )
        value = portfolio_value(self.repo.get_account(self.user_id), self.prices)
        version = self.repo.change_strategy(self.user_id, strategy, reason[:500], self.run_id, value)
        self.repo.write_log(
            self.user_id, "account", f"Changed strategy (v{version})", run_id=self.run_id, agent="trader"
        )
        return StrategyChangeResult(ok=True, message="Strategy updated.", version=version)

    def _refused(self, why: str) -> None:
        self.repo.write_log(
            self.user_id,
            "account",
            f"The trader's strategy change wasn't saved: {why}",
            run_id=self.run_id,
            agent="trader",
        )

"""DynamoDB data access. Every method takes the verified user ID and only ever
touches that user's partition: there is no method that lists another user's data,
except `all_user_ids` which the cleanup Lambda uses.

Money is stored as Decimal, timestamps as UTC ISO-8601 text.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from backend.shared.config import (
    INITIAL_BALANCE,
    LOG_TTL_DAYS,
    MAX_TRADES_PER_RUN,
    SPREAD,
    TRACE_TTL_DAYS,
    Settings,
    get_settings,
    starting_balance,
)
from backend.shared.models import Position, Trade
from backend.shared.money import iso, money, price, utc_now


class TradeRejected(ValueError):
    """The trade breaks a rule (funds, holdings, limits). Nothing was saved."""


class DuplicateTrade(Exception):
    """A trade with the same idempotency key was already saved. Nothing new was saved."""


class AccountMissing(LookupError):
    pass


def new_id(prefix: str = "") -> str:
    """Time-sortable unique ID: 20261223T044644Z-8hex."""
    return f"{prefix}{utc_now().strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"


def idempotency_key(run_id: str, side: str, symbol: str, quantity: int, rationale: str) -> str:
    raw = f"{run_id}|{side}|{symbol}|{quantity}|{rationale.strip()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:40]


def ddb_safe(value: Any) -> Any:
    """DynamoDB rejects floats: store them as Decimal (via text, so no binary rounding noise)."""
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, dict):
        return {k: ddb_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [ddb_safe(v) for v in value]
    return value


def _positions(item: dict[str, Any]) -> dict[str, Position]:
    out: dict[str, Position] = {}
    for symbol, data in (item.get("holdings") or {}).items():
        qty = int(data["quantity"])
        if qty > 0:
            out[symbol] = Position(symbol=symbol, quantity=qty, cost=Decimal(data["cost"]))
    return out


class Repository:
    def __init__(self, settings: Settings | None = None, resource: Any = None):
        self.settings = settings or get_settings()
        self.ddb = resource or boto3.resource("dynamodb", region_name=self.settings.region)
        s = self.settings
        self.accounts = self.ddb.Table(s.accounts_table)
        self.trades = self.ddb.Table(s.trades_table)
        self.history = self.ddb.Table(s.history_table)
        self.strategies = self.ddb.Table(s.strategies_table)
        self.runs = self.ddb.Table(s.runs_table)
        self.logs = self.ddb.Table(s.logs_table)
        self.traces = self.ddb.Table(s.traces_table)
        self.limits = self.ddb.Table(s.limits_table)
        self.client = self.ddb.meta.client

    # ------------------------------------------------------------------ profile

    def ensure_account(self, user_id: str) -> bool:
        """Create the user's one account if it does not exist. Returns True if created.

        A conditional put makes this safe under simultaneous first logins: exactly one wins.
        """
        now = iso()
        try:
            self.accounts.put_item(
                Item={
                    "user_id": user_id,
                    "balance": Decimal(INITIAL_BALANCE),
                    "starting_balance": Decimal(INITIAL_BALANCE),
                    "holdings": {},
                    "version": 0,
                    "next_mode": "trade",
                    "onboarded": False,
                    "style": None,
                    "strategy": "",
                    "strategy_version": 0,
                    "planner_model": None,
                    "trader_model": None,
                    "researcher_model": None,
                    "pushover_user_key": "",
                    "schedule": None,
                    "created_at": now,
                    "updated_at": now,
                },
                ConditionExpression="attribute_not_exists(user_id)",
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def get_account(self, user_id: str) -> dict[str, Any]:
        item = self.accounts.get_item(Key={"user_id": user_id}, ConsistentRead=True).get("Item")
        if not item:
            raise AccountMissing(user_id)
        return item

    def find_account(self, user_id: str) -> dict[str, Any] | None:
        return self.accounts.get_item(Key={"user_id": user_id}, ConsistentRead=True).get("Item")

    def positions(self, user_id: str) -> dict[str, Position]:
        return _positions(self.get_account(user_id))

    def update_settings(self, user_id: str, **fields: Any) -> None:
        allowed = {"planner_model", "trader_model", "researcher_model", "pushover_user_key", "schedule"}
        if not fields or set(fields) - allowed:
            raise ValueError("unsupported settings fields")
        names = {f"#f{i}": k for i, k in enumerate(fields)}
        values: dict[str, Any] = {f":v{i}": v for i, v in enumerate(fields.values())}
        values[":u"] = iso()
        self.accounts.update_item(
            Key={"user_id": user_id},
            UpdateExpression="SET updated_at = :u, " + ", ".join(f"#f{i} = :v{i}" for i in range(len(fields))),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ConditionExpression="attribute_exists(user_id)",
        )

    def onboard(self, user_id: str, style: str, strategy: str, starting_cash: Decimal | None = None) -> bool:
        """Set the starting style once. Returns False if the user already picked one.

        ``starting_cash`` replaces the account's cash and starting balance at the same moment. That
        is only safe before onboarding, when the account can hold nothing yet (runs skip until a
        style is picked), and the condition below checks that it holds nothing."""
        now = iso()
        start = starting_cash if starting_cash is not None else starting_balance(self.find_account(user_id))
        try:
            self.client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": self.settings.accounts_table,
                            "Key": {"user_id": user_id},
                            "UpdateExpression": (
                                "SET onboarded = :t, #st = :style, strategy = :s, strategy_version = :one, "
                                "balance = :b, starting_balance = :b, version = version + :one, updated_at = :now"
                            ),
                            "ConditionExpression": (
                                "attribute_exists(user_id) AND onboarded = :f AND size(holdings) = :zero"
                            ),
                            "ExpressionAttributeNames": {"#st": "style"},
                            "ExpressionAttributeValues": {
                                ":t": True,
                                ":f": False,
                                ":style": style,
                                ":s": strategy,
                                ":one": 1,
                                ":zero": 0,
                                ":b": start,
                                ":now": now,
                            },
                        }
                    },
                    {
                        "Put": {
                            "TableName": self.settings.strategies_table,
                            "Item": {
                                "user_id": user_id,
                                "version": 1,
                                "strategy": strategy,
                                "reason": f"Starting style chosen by the user: {style}",
                                "run_id": None,
                                "created_at": now,
                                "portfolio_value": start,
                                "source": "user",
                            },
                        }
                    },
                ]
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return False
            raise

    # ------------------------------------------------------------------ trading

    def _trade_count_key(self, run_id: str) -> str:
        return f"trades#{run_id}"

    def execute_trade(
        self,
        user_id: str,
        run_id: str,
        side: str,
        symbol: str,
        quantity: int,
        market_price: Decimal,
        rationale: str,
        max_attempts: int = 5,
    ) -> tuple[Trade, Decimal, int]:
        """Buy or sell atomically. Returns (trade, cash after, shares held after).

        One DynamoDB transaction updates the account (guarded by a version number so
        simultaneous trades cannot overwrite each other), stores the trade, claims the
        idempotency key and counts the trade against the per-run limit.
        """
        if side not in ("buy", "sell"):
            raise TradeRejected("side must be buy or sell")
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            raise TradeRejected("quantity must be a positive whole number")
        if market_price <= 0:
            raise TradeRejected(f"no valid price for {symbol}")

        spread = Decimal(SPREAD)
        exec_price = price(market_price * (1 + spread if side == "buy" else 1 - spread))
        total = money(exec_price * quantity)
        key = idempotency_key(run_id, side, symbol, quantity, rationale)
        ttl = int(time.time()) + 7 * 86400

        for _attempt in range(max_attempts):
            account = self.get_account(user_id)
            version = int(account["version"])
            balance = Decimal(account["balance"])
            positions = _positions(account)
            pos = positions.get(symbol)
            realized = Decimal(0)

            if side == "buy":
                if total > balance:
                    raise TradeRejected(
                        f"Insufficient funds: {quantity} {symbol} costs ${total} but cash is ${money(balance)}."
                    )
                new_balance = money(balance - total)
                new_qty = (pos.quantity if pos else 0) + quantity
                new_cost = (pos.cost if pos else Decimal(0)) + total
            else:
                held = pos.quantity if pos else 0
                if held < quantity:
                    raise TradeRejected(f"Cannot sell {quantity} {symbol}: only {held} shares held.")
                assert pos is not None
                avg = pos.cost / pos.quantity
                cost_removed = money(avg * quantity)
                realized = money(total - cost_removed)
                new_balance = money(balance + total)
                new_qty = held - quantity
                new_cost = pos.cost - cost_removed if new_qty else Decimal(0)

            now = iso()
            trade = Trade(
                trade_id=new_id("t-"),
                symbol=symbol,
                side=side,  # type: ignore[arg-type]
                quantity=quantity,
                price=exec_price,
                total=total,
                realized_pnl=realized,
                rationale=rationale,
                timestamp=now,
                run_id=run_id,
            )
            if new_qty:
                holding_update = "holdings.#sym = :pos"
                values: dict[str, Any] = {":pos": {"quantity": new_qty, "cost": money(new_cost)}}
                expr = f"SET balance = :bal, {holding_update}, version = :nv, updated_at = :now"
            else:
                values = {}
                expr = "SET balance = :bal, version = :nv, updated_at = :now REMOVE holdings.#sym"
            values.update({":bal": new_balance, ":v": version, ":nv": version + 1, ":now": now})

            items = [
                {
                    "Update": {
                        "TableName": self.settings.accounts_table,
                        "Key": {"user_id": user_id},
                        "UpdateExpression": expr,
                        "ConditionExpression": "version = :v",
                        "ExpressionAttributeNames": {"#sym": symbol},
                        "ExpressionAttributeValues": values,
                    }
                },
                {
                    "Put": {
                        "TableName": self.settings.limits_table,
                        "Item": {"user_id": user_id, "key": f"idem#{key}", "trade_id": trade.trade_id, "ttl": ttl},
                        "ConditionExpression": "attribute_not_exists(user_id)",
                    }
                },
                {
                    "Update": {
                        "TableName": self.settings.limits_table,
                        "Key": {"user_id": user_id, "key": self._trade_count_key(run_id)},
                        "UpdateExpression": "SET #n = if_not_exists(#n, :zero) + :one, #t = :ttl",
                        "ConditionExpression": "attribute_not_exists(#n) OR #n < :max",
                        "ExpressionAttributeNames": {"#n": "n", "#t": "ttl"},
                        "ExpressionAttributeValues": {
                            ":zero": 0,
                            ":one": 1,
                            ":max": MAX_TRADES_PER_RUN,
                            ":ttl": ttl,
                        },
                    }
                },
                {
                    "Put": {
                        "TableName": self.settings.trades_table,
                        "Item": {
                            "user_id": user_id,
                            "sk": f"{now}#{trade.trade_id}",
                            **trade.model_dump(),
                        },
                    }
                },
            ]
            try:
                self.client.transact_write_items(TransactItems=items)  # type: ignore[arg-type]
                return trade, new_balance, new_qty
            except ClientError as e:
                if e.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                reasons = [r.get("Code") for r in e.response.get("CancellationReasons", [])]
                if len(reasons) > 1 and reasons[1] == "ConditionalCheckFailed":
                    raise DuplicateTrade(key) from e
                if len(reasons) > 2 and reasons[2] == "ConditionalCheckFailed":
                    raise TradeRejected(f"Trade limit reached: at most {MAX_TRADES_PER_RUN} trades per run.") from e
                if reasons and reasons[0] == "ConditionalCheckFailed":
                    continue  # someone else changed the account; re-read and try again
                raise
        raise TradeRejected("The account was busy; the trade was not saved. Try again.")

    # ------------------------------------------------------------------ strategy

    def change_strategy(
        self,
        user_id: str,
        strategy: str,
        reason: str,
        run_id: str | None,
        portfolio_value: Decimal,
        source: str = "trader",
    ) -> int:
        """Save a new strategy version. ``source`` is "trader" (the change_strategy tool) or
        "user_edit" (the user on the Strategy page); "user" marks the starting style."""
        for _ in range(5):
            account = self.get_account(user_id)
            current = int(account.get("strategy_version") or 0)
            now = iso()
            try:
                self.client.transact_write_items(
                    TransactItems=[
                        {
                            "Update": {
                                "TableName": self.settings.accounts_table,
                                "Key": {"user_id": user_id},
                                "UpdateExpression": "SET strategy = :s, strategy_version = :nv, updated_at = :now",
                                "ConditionExpression": "strategy_version = :v",
                                "ExpressionAttributeValues": {
                                    ":s": strategy,
                                    ":nv": current + 1,
                                    ":v": current,
                                    ":now": now,
                                },
                            }
                        },
                        {
                            "Put": {
                                "TableName": self.settings.strategies_table,
                                "Item": {
                                    "user_id": user_id,
                                    "version": current + 1,
                                    "strategy": strategy,
                                    "reason": reason,
                                    "run_id": run_id,
                                    "created_at": now,
                                    "portfolio_value": money(portfolio_value),
                                    "source": source,
                                },
                                "ConditionExpression": "attribute_not_exists(version)",
                            }
                        },
                    ]
                )
                return current + 1
            except ClientError as e:
                if e.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
        raise RuntimeError("could not save the strategy change")

    def strategy_history(self, user_id: str) -> list[dict[str, Any]]:
        return self._query_all(self.strategies, user_id, forward=True)

    # ------------------------------------------------------------------ history, trades

    def record_value(self, user_id: str, value: Decimal, reason: str) -> None:
        self.history.put_item(Item={"user_id": user_id, "ts": f"{iso()}", "value": money(value), "reason": reason})

    def value_history(self, user_id: str, limit: int = 2000) -> list[dict[str, Any]]:
        resp = self.history.query(
            KeyConditionExpression=Key("user_id").eq(user_id), ScanIndexForward=False, Limit=limit
        )
        return list(reversed(resp.get("Items", [])))

    def list_trades(self, user_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        if limit:
            resp = self.trades.query(
                KeyConditionExpression=Key("user_id").eq(user_id), ScanIndexForward=False, Limit=limit
            )
            return list(reversed(resp.get("Items", [])))
        return self._query_all(self.trades, user_id, forward=True)

    # ------------------------------------------------------------------ runs

    def put_run(self, user_id: str, run_id: str, **fields: Any) -> None:
        self.runs.put_item(Item=ddb_safe({"user_id": user_id, "run_id": run_id, "created_at": iso(), **fields}))

    def update_run(self, user_id: str, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        names = {f"#f{i}": k for i, k in enumerate(fields)}
        values = {f":v{i}": ddb_safe(v) for i, v in enumerate(fields.values())}
        self.runs.update_item(
            Key={"user_id": user_id, "run_id": run_id},
            UpdateExpression="SET " + ", ".join(f"#f{i} = :v{i}" for i in range(len(fields))),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

    def get_run(self, user_id: str, run_id: str) -> dict[str, Any] | None:
        return self.runs.get_item(Key={"user_id": user_id, "run_id": run_id}).get("Item")

    def list_runs(self, user_id: str, limit: int = 30) -> list[dict[str, Any]]:
        resp = self.runs.query(KeyConditionExpression=Key("user_id").eq(user_id), ScanIndexForward=False, Limit=limit)
        return resp.get("Items", [])

    def finish_run(self, user_id: str, run_id: str, success: bool, next_mode: str | None, **fields: Any) -> None:
        """Record the final status; switch the mode only after a successful run."""
        self.update_run(user_id, run_id, finished_at=iso(), **fields)
        if success and next_mode:
            self.accounts.update_item(
                Key={"user_id": user_id},
                UpdateExpression="SET next_mode = :m, latest_appraisal = :a, latest_run_id = :r",
                ExpressionAttributeValues={
                    ":m": next_mode,
                    ":a": fields.get("appraisal", ""),
                    ":r": run_id,
                },
            )

    # ------------------------------------------------------------------ logs

    def write_log(
        self,
        user_id: str,
        kind: str,
        message: str,
        run_id: str | None = None,
        agent: str | None = None,
        tool: str | None = None,
        phase: str | None = None,
    ) -> None:
        """One activity line. ``agent`` (planner, researcher, trader), ``tool`` (a tool's name, never
        its arguments) and ``phase`` (start or end) let the Run now window show each agent's work."""
        now = iso()
        item: dict[str, Any] = {
            "user_id": user_id,
            "sk": f"{now}#{secrets.token_hex(3)}",
            "datetime": now,
            "type": kind[:20],
            "message": message[:500],
            "run_id": run_id,
            "ttl": int(time.time()) + LOG_TTL_DAYS * 86400,
        }
        extra = {"agent": agent, "tool": tool[:80] if tool else None, "phase": phase}
        item.update({k: v for k, v in extra.items() if v})
        self.logs.put_item(Item=item)

    def read_run_logs(self, user_id: str, run_id: str, since: str, limit: int = 400) -> list[dict[str, Any]]:
        """The activity lines of one run, oldest first, written at or after ``since`` (the run's start)."""
        rows: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("user_id").eq(user_id) & Key("sk").gte(since),
            "ScanIndexForward": True,
        }
        while len(rows) < limit:
            resp = self.logs.query(**kwargs)
            rows.extend(r for r in resp.get("Items", []) if r.get("run_id") == run_id)
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        return rows[:limit]

    def read_logs(self, user_id: str, last_n: int = 40) -> list[dict[str, Any]]:
        resp = self.logs.query(KeyConditionExpression=Key("user_id").eq(user_id), ScanIndexForward=False, Limit=last_n)
        return list(reversed(resp.get("Items", [])))

    # ------------------------------------------------------------------ run traces

    def put_trace_span(self, user_id: str, run_id: str, span_id: str, **fields: Any) -> None:
        """One span of a run's trace (the dashboard's Trace card): a step, an agent, a model call or a
        tool call, by name only. Its sort key is ``<run_id>#<span_id>``, so one query reads a run."""
        item: dict[str, Any] = {
            "user_id": user_id,
            "sk": f"{run_id}#{span_id}",
            "run_id": run_id,
            "span_id": span_id,
            "ttl": int(time.time()) + TRACE_TTL_DAYS * 86400,
        }
        item.update({k: ddb_safe(v) for k, v in fields.items() if v is not None})
        self.traces.put_item(Item=item)

    def end_trace_span(self, user_id: str, run_id: str, span_id: str, **fields: Any) -> None:
        """Adds the end time and results (error, tokens, server) to a span saved when it started."""
        values = {k: ddb_safe(v) for k, v in fields.items() if v is not None}
        values["ttl"] = int(time.time()) + TRACE_TTL_DAYS * 86400  # also when the start was never saved
        names = {f"#f{i}": k for i, k in enumerate(values)}
        self.traces.update_item(
            Key={"user_id": user_id, "sk": f"{run_id}#{span_id}"},
            UpdateExpression="SET " + ", ".join(f"{n} = :v{i}" for i, n in enumerate(names)),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues={f":v{i}": v for i, v in enumerate(values.values())},
        )

    def read_trace(self, user_id: str, run_id: str, limit: int = 1000) -> list[dict[str, Any]]:
        """The saved spans of one of the user's runs, in no particular order."""
        rows: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("user_id").eq(user_id) & Key("sk").begins_with(f"{run_id}#")
        }
        while len(rows) < limit:
            resp = self.traces.query(**kwargs)
            rows.extend(resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        return rows[:limit]

    # ------------------------------------------------------------------ reset and delete

    def _query_all(self, table: Any, user_id: str, forward: bool = True) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {"KeyConditionExpression": Key("user_id").eq(user_id), "ScanIndexForward": forward}
        while True:
            resp = table.query(**kwargs)
            items.extend(resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                return items
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    def _delete_partition(self, table: Any, user_id: str, sort_key: str, keep: set[str] | None = None) -> None:
        with table.batch_writer() as batch:
            for item in self._query_all(table, user_id):
                if keep and item[sort_key] in keep:
                    continue
                batch.delete_item(Key={"user_id": user_id, sort_key: item[sort_key]})

    def clear_logs(self, user_id: str) -> None:
        """Delete the user's activity log only; trades, holdings, history, strategies and runs stay."""
        self._delete_partition(self.logs, user_id, "sk")

    def reset_account(self, user_id: str) -> None:
        """Back to the starting cash (INITIAL_BALANCE, $25,000) with no holdings, trades, history or
        strategy; style picked again. A reset also moves an older $10,000 account to the new amount."""
        for table, sk in (
            (self.trades, "sk"),
            (self.history, "ts"),
            (self.strategies, "version"),
            (self.runs, "run_id"),
            (self.logs, "sk"),
            (self.traces, "sk"),
        ):
            self._delete_partition(table, user_id, sk)
        self.accounts.update_item(
            Key={"user_id": user_id},
            UpdateExpression=(
                "SET balance = :b, starting_balance = :b, holdings = :h, version = version + :one, next_mode = :m, "
                "onboarded = :f, #st = :null, strategy = :e, strategy_version = :zero, latest_appraisal = :e, "
                "latest_run_id = :null, updated_at = :now"
            ),
            ConditionExpression="attribute_exists(user_id)",
            ExpressionAttributeNames={"#st": "style"},
            ExpressionAttributeValues={
                ":b": Decimal(INITIAL_BALANCE),
                ":h": {},
                ":one": 1,
                ":m": "trade",
                ":f": False,
                ":null": None,
                ":e": "",
                ":zero": 0,
                ":now": iso(),
            },
        )

    def delete_user(self, user_id: str) -> None:
        for table, sk in (
            (self.trades, "sk"),
            (self.history, "ts"),
            (self.strategies, "version"),
            (self.runs, "run_id"),
            (self.logs, "sk"),
            (self.traces, "sk"),
            (self.limits, "key"),
        ):
            self._delete_partition(table, user_id, sk)
        self.accounts.delete_item(Key={"user_id": user_id})

    def all_user_ids(self) -> list[str]:
        ids: list[str] = []
        kwargs: dict[str, Any] = {"ProjectionExpression": "user_id"}
        while True:
            resp = self.accounts.scan(**kwargs)
            ids.extend(str(i["user_id"]) for i in resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                return ids
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

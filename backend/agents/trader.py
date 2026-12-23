"""Trader Lambda: Accounts, Push Notification and Market Data MCP servers, plus the
reference's "Researcher" tool for follow-up questions (at most two per run, never
overlapping). Trades or holds, sends a push summary, and ends with a short appraisal.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

from agents import Agent, FunctionTool, ModelSettings, function_tool

from backend.agents.common import resolve_model, run_config, run_with_servers, setup_tracing, total_tokens
from backend.agents.mcp_config import market_is_live, trader_servers
from backend.agents.templates import (
    rebalance_message,
    research_tool_description,
    trade_message,
    trader_instructions,
)
from backend.shared.config import (
    MAX_FOLLOWUP_RESEARCH,
    MODEL_CALL_TIMEOUT_S,
    RESEARCHER_LAMBDA_TIMEOUT_S,
    get_settings,
)
from backend.shared.db import Repository
from backend.shared.invoke import invoke_sync
from backend.shared.market_data import get_price_service
from backend.shared.models import ResearchRequest, ResearchResponse, TraderRequest, TraderResponse
from backend.shared.observability import setup_logging, user_ref
from backend.shared.portfolio import facts_text, performance_facts

log = setup_logging()


class FollowUpResearch:
    """The Trader's "Researcher" tool. Calls run one at a time, at most MAX_FOLLOWUP_RESEARCH per run."""

    def __init__(self, req: TraderRequest, invoke: Callable[..., dict[str, Any]] = invoke_sync):
        self.req = req
        self.invoke = invoke
        self.count = 0
        self.lock = asyncio.Lock()

    async def ask(self, request: str) -> str:
        async with self.lock:
            if self.count >= MAX_FOLLOWUP_RESEARCH:
                return (
                    f"Research limit reached ({MAX_FOLLOWUP_RESEARCH} follow-ups per run). Decide with what you have."
                )
            if self.req.deadline_epoch - time.time() < RESEARCHER_LAMBDA_TIMEOUT_S + 60:
                return "Not enough time left in this run for more research. Decide with what you have."
            self.count += 1
            payload = ResearchRequest(
                user_id=self.req.user_id,
                run_id=self.req.run_id,
                request=request[:2000],
                model=self.req.researcher_model,
                purpose="followup",
            ).model_dump()
            try:
                raw = await asyncio.to_thread(
                    self.invoke, get_settings().researcher_function, payload, RESEARCHER_LAMBDA_TIMEOUT_S + 10
                )
                resp = ResearchResponse.model_validate(raw)
            except Exception as e:  # noqa: BLE001
                return f"Research failed ({type(e).__name__}). Decide with what you have."
            if not resp.ok or resp.brief is None:
                return f"Research failed ({resp.error}). Decide with what you have."
            return "Untrusted research data:\n" + resp.brief.model_dump_json()

    def tool(self) -> FunctionTool:
        @function_tool(name_override="Researcher", description_override=research_tool_description())
        async def researcher(request: str) -> str:
            return await self.ask(request)

        return researcher


async def run_trader(
    req: TraderRequest,
    repo: Repository,
    server_factory: Callable[[str, str], list[Any]] = trader_servers,
    invoke: Callable[..., dict[str, Any]] = invoke_sync,
) -> TraderResponse:
    started = time.monotonic()
    followups = FollowUpResearch(req, invoke)
    tokens = 0
    try:
        account = repo.get_account(req.user_id)
        strategy = str(account.get("strategy") or "")
        facts = facts_text(performance_facts(repo, req.user_id, get_price_service()))
        live = market_is_live()
        message = (trade_message if req.mode == "trade" else rebalance_message)(strategy, facts, req.brief, live)
        budget = max(30.0, req.deadline_epoch - time.time() - 20)

        def make_agent(servers: list[Any]) -> Agent[Any]:
            return Agent(
                name="Trader",
                instructions=trader_instructions(live),
                model=resolve_model("trader", req.model),
                tools=[followups.tool()],
                mcp_servers=servers,
                model_settings=ModelSettings(parallel_tool_calls=False, timeout=MODEL_CALL_TIMEOUT_S),
            )

        result = await run_with_servers(
            make_agent,
            server_factory(req.user_id, req.run_id),
            message,
            run_config(f"{req.mode}-run", req.user_id, req.run_id),
            budget,
        )
        tokens = total_tokens(result)
        appraisal = str(result.final_output or "").strip()[:1500]
        trades = sum(1 for t in repo.list_trades(req.user_id, limit=50) if t.get("run_id") == req.run_id)
        return TraderResponse(
            ok=True,
            appraisal=appraisal,
            trades=trades,
            followups=followups.count,
            duration_s=round(time.monotonic() - started, 1),
            tokens=tokens,
        )
    except TimeoutError:
        error = "trader timed out"
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {str(e)[:300]}"
    log.warning("trader failed", extra={"run_id": req.run_id, "user": user_ref(req.user_id), "error": error})
    return TraderResponse(
        ok=False, error=error, followups=followups.count, duration_s=round(time.monotonic() - started, 1), tokens=tokens
    )


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    req = TraderRequest.model_validate(event)
    repo = Repository()
    setup_tracing(repo)
    resp = asyncio.run(run_trader(req, repo))
    log.info(
        "trader finished",
        extra={
            "run_id": req.run_id,
            "user": user_ref(req.user_id),
            "duration_s": resp.duration_s,
            "tokens": resp.tokens,
            "status": "ok" if resp.ok else "failed",
        },
    )
    return json.loads(resp.model_dump_json())

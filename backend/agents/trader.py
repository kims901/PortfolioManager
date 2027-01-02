"""Trader Lambda: Accounts, Push Notification and Market Data MCP servers, plus the
reference's "Researcher" tool for follow-up questions (at most MAX_FOLLOWUP_RESEARCH per run, never
overlapping). Trades or holds, sends a push summary, and ends with a short appraisal.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

from agents import Agent, FunctionTool, MaxTurnsExceeded, ModelSettings, function_tool, get_current_span

from backend.agents.cancel import CancelHooks, RunCancelled
from backend.agents.common import (
    classify_error,
    resolve_model,
    run_config,
    run_with_servers,
    setup_tracing,
    total_tokens,
)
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
    TRADER_MAX_TURNS,
    get_settings,
)
from backend.shared.db import Repository
from backend.shared.invoke import invoke_sync
from backend.shared.market_data import get_price_service
from backend.shared.market_hours import is_exchange_open
from backend.shared.models import ResearchRequest, ResearchResponse, TraderRequest, TraderResponse
from backend.shared.observability import (
    current_span_id,
    error_fields,
    log_context,
    setup_logging,
    span,
    trace_to,
    user_ref,
)
from backend.shared.portfolio import facts_text, performance_facts
from backend.shared.run_trace import RunTraceRecorder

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
                log.info("follow-up research refused: limit reached", extra={"followups": self.count})
                return (
                    f"Research limit reached ({MAX_FOLLOWUP_RESEARCH} follow-ups per run). Do not call the "
                    "Researcher again; decide with what you have."
                )
            left = round(self.req.deadline_epoch - time.time())
            if left < RESEARCHER_LAMBDA_TIMEOUT_S + 60:
                log.info("follow-up research refused: not enough time", extra={"seconds_left": left})
                return "Not enough time left in this run for more research. Decide with what you have."
            self.count += 1
            tool_span = get_current_span()  # the agent's "Researcher" tool call, for the run's trace
            with span(
                "follow-up research",
                followup=self.count,
                trace_kind="step",
                trace_name="Ask the Researcher",
                trace_parent=str(tool_span.span_id) if tool_span is not None else None,
            ) as step:
                payload = ResearchRequest(
                    user_id=self.req.user_id,
                    run_id=self.req.run_id,
                    request=request[:2000],
                    model=self.req.researcher_model,
                    purpose="followup",
                    parent_span_id=current_span_id(),
                ).model_dump()
                try:
                    raw = await asyncio.to_thread(
                        self.invoke, get_settings().researcher_function, payload, RESEARCHER_LAMBDA_TIMEOUT_S + 10
                    )
                    resp = ResearchResponse.model_validate(raw)
                except Exception as e:  # noqa: BLE001 - the trader carries on without it
                    step.update(outcome="failed", **error_fields(e))
                    return f"Research failed ({type(e).__name__}). Decide with what you have."
                step["tokens"] = resp.tokens
                if not resp.ok or resp.brief is None:
                    step.update(outcome="failed", error_type=resp.error_type, error=resp.error)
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
    with (
        log_context(run_id=req.run_id, user=user_ref(req.user_id), component="trader", mode=req.mode),
        trace_to(RunTraceRecorder(repo, req.user_id, req.run_id)),
        span(
            "trade",
            parent_span_id=req.parent_span_id,
            model=req.model,
            trace_kind="step",
            trace_name="Trade" if req.mode == "trade" else "Rebalance",
        ) as step,
    ):
        resp = await _run_trader(req, repo, server_factory, invoke)
        step.update(
            tokens=resp.tokens,
            trades=resp.trades,
            followups=resp.followups,
            outcome="ok" if resp.ok else "failed",
            error_type=resp.error_type,
        )
        return resp


async def _run_trader(
    req: TraderRequest,
    repo: Repository,
    server_factory: Callable[[str, str], list[Any]],
    invoke: Callable[..., dict[str, Any]],
) -> TraderResponse:
    started = time.monotonic()
    followups = FollowUpResearch(req, invoke)
    tokens = 0
    budget = 0.0
    try:
        account = repo.get_account(req.user_id)
        strategy = str(account.get("strategy") or "")
        facts = facts_text(performance_facts(repo, req.user_id, get_price_service()))
        live = market_is_live()
        # A Run now can start while the market is closed; say so, since prices are then the last ones.
        closed = live and not is_exchange_open()
        message = (trade_message if req.mode == "trade" else rebalance_message)(
            strategy, facts, req.brief, live, closed
        )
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
            CancelHooks(repo, req.user_id, req.run_id),
            max_turns=TRADER_MAX_TURNS,
        )
        tokens = total_tokens(result)
        appraisal = str(result.final_output or "").strip()[:1500]
        trades = _trades_in_run(repo, req)
        return TraderResponse(
            ok=True,
            appraisal=appraisal,
            trades=trades,
            followups=followups.count,
            duration_s=round(time.monotonic() - started, 1),
            tokens=tokens,
        )
    except MaxTurnsExceeded as e:
        # The trades it made are saved. With at least one, the run did its work and only the
        # push and the appraisal are missing, so it counts as done; with none, it failed.
        tokens = total_tokens(e.run_data) if e.run_data is not None else 0
        trades = _trades_in_run(repo, req)
        log.warning("trader stopped at its turn limit", extra={"max_turns": TRADER_MAX_TURNS, "trades": trades})
        if trades:
            return TraderResponse(
                ok=True,
                appraisal=(
                    f"The Trader reached its limit of {TRADER_MAX_TURNS} steps after {trades} "
                    f"trade{'s' if trades != 1 else ''}, before it wrote its appraisal."
                ),
                trades=trades,
                followups=followups.count,
                duration_s=round(time.monotonic() - started, 1),
                tokens=tokens,
            )
        error_type, error = "max_turns", f"Max turns ({TRADER_MAX_TURNS}) exceeded before any trade"
    except RunCancelled:
        error_type, error = "cancelled", "the run was cancelled"
        log.info("trader stopped: the run was cancelled")
    except TimeoutError:
        error_type, error = "timeout", f"trader timed out after {int(budget)} s"
        log.warning("trader timed out", extra={"error_type": error_type, "timeout_s": int(budget)})
    except Exception as e:  # noqa: BLE001
        error_type, error = classify_error(e)
        log.warning("trader failed", exc_info=True, extra={"error_type": error_type})
    return TraderResponse(
        ok=False,
        error=error,
        error_type=error_type,
        trades=_trades_in_run(repo, req),  # trades made before the failure are saved, so count them
        followups=followups.count,
        duration_s=round(time.monotonic() - started, 1),
        tokens=tokens,
    )


def _trades_in_run(repo: Repository, req: TraderRequest) -> int:
    """How many trades this run saved (at most MAX_TRADES_PER_RUN, so the newest 50 cover them)."""
    try:
        return sum(1 for t in repo.list_trades(req.user_id, limit=50) if t.get("run_id") == req.run_id)
    except Exception:  # noqa: BLE001 - a count for the run record, never a reason to fail
        return 0


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    req = TraderRequest.model_validate(event)
    repo = Repository()
    setup_tracing(repo)
    with log_context(lambda_request_id=getattr(context, "aws_request_id", None)):
        resp = asyncio.run(run_trader(req, repo))
    return json.loads(resp.model_dump_json())

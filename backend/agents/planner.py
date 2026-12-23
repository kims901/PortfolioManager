"""Planner Lambda: one run for one user, started by the user's schedule or "Run now".

Plain code handles market hours, the per-user lock, limits, the trade/rebalance
mode, ordering and status. The only LLM call here decides the research focus.
Then it invokes the Researcher, and the Trader with the brief. If that first
research fails, nothing is traded: the failure is recorded and the run stops.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agents import Agent, ModelSettings, Runner

from backend.agents.common import resolve_model, run_config, setup_tracing
from backend.agents.templates import planner_instructions, planner_message
from backend.shared.config import (
    PLANNER_FOCUS_TIMEOUT_S,
    PLANNER_MODEL,
    RESEARCHER_LAMBDA_TIMEOUT_S,
    TRADER_LAMBDA_TIMEOUT_S,
    Settings,
    get_settings,
    user_models,
)
from backend.shared.db import Repository, new_id
from backend.shared.invoke import invoke_sync
from backend.shared.limits import RUN_LOCK_SECONDS, LimitExceeded, Locks, RateLimiter
from backend.shared.market_data import get_price_service
from backend.shared.market_hours import is_market_open
from backend.shared.models import (
    Mode,
    PlannerEvent,
    ResearchFocus,
    ResearchRequest,
    ResearchResponse,
    TraderRequest,
    TraderResponse,
)
from backend.shared.money import iso
from backend.shared.observability import emit_metric, setup_logging, user_ref
from backend.shared.portfolio import facts_text, performance_facts, portfolio_value

log = setup_logging()

LAMBDA_BUDGET_S = 900
SAFETY_MARGIN_S = 45


@dataclass
class PlannerDeps:
    repo: Repository
    settings: Settings
    invoke: Callable[..., dict[str, Any]] = invoke_sync
    market_open: Callable[[bool], bool] = is_market_open
    started: float = field(default_factory=time.time)


def _default_focus(mode: str, symbols: list[str]) -> ResearchFocus:
    if mode == "rebalance" and symbols:
        return ResearchFocus(
            focus=f"Latest news and outlook for current holdings: {', '.join(symbols)}.",
            symbols=symbols[:8],
            reason="Fallback focus on existing holdings.",
        )
    return ResearchFocus(
        focus="Notable market news today and opportunities that fit the strategy.",
        symbols=[],
        reason="Fallback general focus.",
    )


async def decide_focus(mode: str, strategy: str, facts: str, user_id: str, run_id: str) -> ResearchFocus:
    agent: Agent[Any] = Agent(
        name="Planner",
        instructions=planner_instructions(),
        model=resolve_model("planner", PLANNER_MODEL),
        output_type=ResearchFocus,
        model_settings=ModelSettings(timeout=PLANNER_FOCUS_TIMEOUT_S),
    )
    result = await asyncio.wait_for(
        Runner.run(
            agent, planner_message(mode, strategy, facts), max_turns=2, run_config=run_config("plan", user_id, run_id)
        ),
        PLANNER_FOCUS_TIMEOUT_S,
    )
    focus: ResearchFocus = result.final_output_as(ResearchFocus)
    return focus


def _research_request(focus: ResearchFocus, mode: str) -> str:
    symbols = f" Symbols to look at: {', '.join(focus.symbols)}." if focus.symbols else ""
    goal = "new opportunities" if mode == "trade" else "news affecting the existing holdings"
    return f"{focus.focus}{symbols} This research is for a simulated trading run looking for {goal}."


def run_planner(event: PlannerEvent, deps: PlannerDeps) -> dict[str, Any]:
    repo, settings = deps.repo, deps.settings
    user_id = event.user_id
    run_id = event.run_id or new_id("r-")
    deadline = deps.started + LAMBDA_BUDGET_S - SAFETY_MARGIN_S
    who = user_ref(user_id)

    def record(status: str, **extra: Any) -> dict[str, Any]:
        if repo.get_run(user_id, run_id):
            repo.update_run(user_id, run_id, status=status, finished_at=iso(), **extra)
        else:
            repo.put_run(user_id, run_id, status=status, trigger=event.trigger, finished_at=iso(), **extra)
        log.info("run skipped", extra={"run_id": run_id, "user": who, "status": status})
        return {"run_id": run_id, "status": status}

    account = repo.find_account(user_id)
    if not account:
        return {"run_id": run_id, "status": "skipped_not_ready"}
    if not account.get("onboarded"):
        return record("skipped_not_ready", error="Pick a starting style first.")

    prices = get_price_service()
    if not settings.run_even_when_market_is_closed and not deps.market_open(prices.source == "simulator"):
        return record("skipped_market_closed")  # exits before any LLM call

    locks = Locks(repo)
    if not locks.acquire(user_id, "run", run_id, RUN_LOCK_SECONDS):
        existing = repo.get_run(user_id, run_id)
        if existing and existing.get("status") == "running":
            return {"run_id": run_id, "status": "skipped_locked"}  # a duplicate delivery of this same run
        return record("skipped_locked", error="Another run for this user is in progress.")

    status = "failed"
    mode: Mode = "rebalance" if account.get("next_mode") == "rebalance" else "trade"
    model, researcher_model = user_models(account, settings)
    t0 = time.time()
    tokens = 0
    try:
        try:
            RateLimiter(repo).daily_runs(user_id, settings.daily_run_cap)
        except LimitExceeded as e:
            status = "skipped_limit"
            return record(status, error=str(e))

        fields = {
            "status": "running",
            "mode": mode,
            "trigger": event.trigger,
            "model": model,
            "researcher_model": researcher_model,
            "started_at": iso(),
        }
        if repo.get_run(user_id, run_id):
            repo.update_run(user_id, run_id, **fields)
        else:
            repo.put_run(user_id, run_id, **fields)
        repo.write_log(user_id, "trace", f"Run started ({mode})", run_id=run_id)

        facts = performance_facts(repo, user_id, prices)
        strategy = str(account.get("strategy") or "")
        try:
            focus = asyncio.run(decide_focus(mode, strategy, facts_text(facts), user_id, run_id))
        except Exception as e:  # noqa: BLE001 - fall back to a focus chosen in code
            log.warning("planner focus failed", extra={"run_id": run_id, "error": type(e).__name__})
            focus = _default_focus(mode, [p.symbol for p in facts.positions])
        repo.update_run(user_id, run_id, focus=focus.model_dump())

        research_payload = ResearchRequest(
            user_id=user_id,
            run_id=run_id,
            request=_research_request(focus, mode),
            model=researcher_model,
            purpose="initial",
        ).model_dump()
        try:
            research = ResearchResponse.model_validate(
                deps.invoke(settings.researcher_function, research_payload, RESEARCHER_LAMBDA_TIMEOUT_S + 10)
            )
        except Exception as e:  # noqa: BLE001
            research = ResearchResponse(ok=False, error=f"{type(e).__name__}: {str(e)[:200]}")
        tokens += research.tokens
        if not research.ok or research.brief is None:
            status = "research_failed"
            repo.finish_run(
                user_id,
                run_id,
                success=False,
                next_mode=None,
                status=status,
                error=research.error or "research returned no brief",
                tokens=tokens,
                duration_s=round(time.time() - t0, 1),
            )
            repo.write_log(user_id, "trace", "Research failed; no trades this run", run_id=run_id)
            return {"run_id": run_id, "status": status}
        repo.update_run(user_id, run_id, brief=research.brief.model_dump())

        remaining = deadline - time.time()
        if remaining < 120:
            raise TimeoutError("not enough time left for the trader")
        trader_deadline = time.time() + min(remaining - 15, TRADER_LAMBDA_TIMEOUT_S - 20)
        trader_payload = TraderRequest(
            user_id=user_id,
            run_id=run_id,
            mode=mode,
            model=model,  # type: ignore[arg-type]
            researcher_model=researcher_model,
            brief=research.brief,
            deadline_epoch=trader_deadline,
        ).model_dump(mode="json")
        trader = TraderResponse.model_validate(
            deps.invoke(settings.trader_function, trader_payload, int(min(remaining, TRADER_LAMBDA_TIMEOUT_S + 10)))
        )
        tokens += trader.tokens
        try:
            repo.record_value(user_id, portfolio_value(repo.get_account(user_id), prices), reason="run_end")
        except Exception:  # noqa: BLE001,S110 - the chart point is not critical
            pass
        if trader.ok:
            status = "succeeded"
            repo.finish_run(
                user_id,
                run_id,
                success=True,
                next_mode="rebalance" if mode == "trade" else "trade",
                status=status,
                appraisal=trader.appraisal,
                trades=trader.trades,
                followups=trader.followups,
                tokens=tokens,
                duration_s=round(time.time() - t0, 1),
            )
        else:
            repo.finish_run(
                user_id,
                run_id,
                success=False,
                next_mode=None,
                status="failed",
                error=trader.error or "trader failed",
                trades=trader.trades,
                tokens=tokens,
                duration_s=round(time.time() - t0, 1),
            )
        return {"run_id": run_id, "status": status}
    except Exception as e:  # noqa: BLE001 - always save a final status
        status = "failed"
        repo.finish_run(
            user_id,
            run_id,
            success=False,
            next_mode=None,
            status=status,
            error=f"{type(e).__name__}: {str(e)[:300]}",
            tokens=tokens,
            duration_s=round(time.time() - t0, 1),
        )
        return {"run_id": run_id, "status": status}
    finally:
        locks.release(user_id, "run", run_id)
        if status in ("failed", "research_failed"):
            emit_metric("FailedRuns", 1, Service="planner")
        log.info(
            "run finished",
            extra={
                "run_id": run_id,
                "user": who,
                "status": status,
                "tokens": tokens,
                "duration_s": round(time.time() - t0, 1),
            },
        )


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    started = time.time()
    parsed = PlannerEvent.model_validate({k: event.get(k) for k in ("user_id", "trigger", "run_id") if event.get(k)})
    repo = Repository()
    setup_tracing(repo)
    return run_planner(parsed, PlannerDeps(repo=repo, settings=get_settings(), started=started))

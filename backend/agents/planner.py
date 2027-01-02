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

from backend.agents.cancel import is_cancelled
from backend.agents.common import classify_error, resolve_model, run_config, setup_tracing
from backend.agents.templates import planner_instructions, planner_message
from backend.shared.config import (
    PLANNER_FOCUS_TIMEOUT_S,
    RESEARCHER_LAMBDA_TIMEOUT_S,
    SCHEDULE_NEEDS_PREMIUM,
    TRADER_LAMBDA_TIMEOUT_S,
    Settings,
    get_settings,
    user_models,
    user_planner_model,
)
from backend.shared.db import Repository, new_id
from backend.shared.invoke import AgentInvokeError, invoke_sync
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
from backend.shared.observability import (
    current_span_id,
    emit_metric,
    log_context,
    setup_logging,
    span,
    trace_to,
    user_ref,
)
from backend.shared.plans import premium_status_for_run
from backend.shared.portfolio import facts_text, performance_facts, portfolio_value
from backend.shared.run_trace import RunTraceRecorder

log = setup_logging()

LAMBDA_BUDGET_S = 900
SAFETY_MARGIN_S = 45


@dataclass
class PlannerDeps:
    repo: Repository
    settings: Settings
    invoke: Callable[..., dict[str, Any]] = invoke_sync
    market_open: Callable[[bool], bool] = is_market_open
    # True, False, or None when Clerk can't say (then the run is treated as a standard user's)
    premium: Callable[[str], bool | None] = premium_status_for_run
    # Removes the user's EventBridge schedule (a scheduled run for a user who isn't premium)
    delete_schedule: Callable[[str], None] | None = None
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


async def decide_focus(mode: str, strategy: str, facts: str, user_id: str, run_id: str, model: str) -> ResearchFocus:
    agent: Agent[Any] = Agent(
        name="Planner",
        instructions=planner_instructions(),
        model=resolve_model("planner", model),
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


def _error_type(e: BaseException) -> str:
    return e.kind if isinstance(e, AgentInvokeError) else classify_error(e)[0]


# Plain words for the Activity log when a run stops before any agent works.
SKIP_REASONS = {
    "skipped_market_closed": "the market is closed",
    "skipped_locked": "another run is in progress",
    "skipped_limit": "the daily run limit is reached",
    "skipped_not_ready": "pick a starting style first",
    "skipped_not_premium": "scheduled runs need a Premium account, so the schedule is paused",
}


def _pause_schedule(deps: PlannerDeps, user_id: str, account: dict[str, Any]) -> None:
    """Stop a non-premium user's schedule: remove the EventBridge schedule and mark it paused."""
    try:
        if deps.delete_schedule is not None:
            deps.delete_schedule(user_id)
        else:
            from backend.shared.schedules import ScheduleManager

            ScheduleManager(deps.settings).delete(user_id)
    except Exception:  # the run is skipped either way; the next one tries again
        log.warning("could not remove the schedule of a user who isn't premium", exc_info=True)
        return
    cfg = account.get("schedule")
    if isinstance(cfg, dict) and cfg.get("enabled"):
        deps.repo.update_settings(user_id, schedule={**cfg, "enabled": False})


def run_planner(event: PlannerEvent, deps: PlannerDeps) -> dict[str, Any]:
    """One traced run: every log line inside carries the run ID, and each step is a span. The steps
    and agent calls are also saved as the run's trace (the dashboard's Trace card)."""
    run_id = event.run_id or new_id("r-")
    with (
        log_context(run_id=run_id, user=user_ref(event.user_id), component="planner", trigger=event.trigger),
        trace_to(RunTraceRecorder(deps.repo, event.user_id, run_id)),
        span("run", parent_span_id=event.parent_span_id, trace_kind="run", trace_name="Planner run") as step,
    ):
        out = _run_planner(event, deps, run_id)
        step["status"] = out["status"]
        step["outcome"] = "failed" if out["status"] in ("failed", "research_failed") else "ok"
        return out


def _run_planner(event: PlannerEvent, deps: PlannerDeps, run_id: str) -> dict[str, Any]:
    repo, settings = deps.repo, deps.settings
    user_id = event.user_id
    deadline = deps.started + LAMBDA_BUDGET_S - SAFETY_MARGIN_S

    def record(status: str, **extra: Any) -> dict[str, Any]:
        if repo.get_run(user_id, run_id):
            repo.update_run(user_id, run_id, status=status, finished_at=iso(), **extra)
        else:
            repo.put_run(user_id, run_id, status=status, trigger=event.trigger, finished_at=iso(), **extra)
        log.info("run skipped", extra={"status": status, "reason": extra.get("error")})
        repo.write_log(
            user_id, "trace", f"Run skipped: {SKIP_REASONS.get(status, status)}", run_id=run_id, agent="planner"
        )
        return {"run_id": run_id, "status": status}

    def stop_if_cancelled(**extra: Any) -> dict[str, Any] | None:
        """The user cancelled the run: keep it cancelled and stop (the API already freed the lock)."""
        if not is_cancelled(repo, user_id, run_id):
            return None
        repo.update_run(user_id, run_id, status="cancelled", **extra)
        log.info("run cancelled", extra={"stage": stage})
        return {"run_id": run_id, "status": "cancelled"}

    stage = "setup"  # which step was running, for the error message and logs
    if stopped := stop_if_cancelled():  # cancelled while still queued
        return stopped

    account = repo.find_account(user_id)
    if not account:
        return {"run_id": run_id, "status": "skipped_not_ready"}
    if not account.get("onboarded"):
        return record("skipped_not_ready", error="Pick a starting style first.")

    # Premium comes from Clerk (no session token here). Only premium users may have a schedule:
    # a scheduled run for a user Clerk says isn't premium is skipped and their schedule paused
    # (kept in the account, so saving it again as a premium user restores it). If Clerk can't
    # say, the run goes ahead as a standard user's, so an outage never removes a schedule.
    premium = deps.premium(user_id)
    if event.trigger == "schedule" and premium is False:
        _pause_schedule(deps, user_id, account)
        return record("skipped_not_premium", error=SCHEDULE_NEEDS_PREMIUM)

    # A closed market stops a scheduled run unless RUN_EVEN_WHEN_MARKET_IS_CLOSED, and Run now unless
    # RUN_NOW_WHEN_MARKET_IS_CLOSED (on by default). A run that goes ahead trades at the latest prices.
    prices = get_price_service()
    closed_ok = (
        settings.run_even_when_market_is_closed
        if event.trigger == "schedule"
        else settings.run_now_when_market_is_closed
    )
    if not closed_ok and not deps.market_open(prices.source == "simulator"):
        return record("skipped_market_closed")  # exits before any LLM call

    locks = Locks(repo)
    if not locks.acquire(user_id, "run", run_id, RUN_LOCK_SECONDS):
        existing = repo.get_run(user_id, run_id)
        if existing and existing.get("status") == "running":
            return {"run_id": run_id, "status": "skipped_locked"}  # a duplicate delivery of this same run
        return record("skipped_locked", error="Another run for this user is in progress.")

    status = "failed"
    # Run now may pick the mode for this one run; otherwise (and always for scheduled runs) it is
    # the account's next_mode. The flip after a successful run goes from the mode that ran.
    if event.mode and event.trigger != "schedule":
        mode: Mode = event.mode
    else:
        mode = "rebalance" if account.get("next_mode") == "rebalance" else "trade"
    # Scheduled runs use the schedule's models.
    scheduled = event.trigger == "schedule"
    model, researcher_model = user_models(account, settings, premium=premium is True, scheduled=scheduled)
    planner_model = user_planner_model(account, settings, premium=premium is True, scheduled=scheduled)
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
            "agent": "planner",  # which agent is working now; the Run now overlay shows it
            "mode": mode,
            "trigger": event.trigger,
            "model": model,
            "researcher_model": researcher_model,
            "planner_model": planner_model,
            "started_at": iso(),
        }
        if repo.get_run(user_id, run_id):
            repo.update_run(user_id, run_id, **fields)
        else:
            repo.put_run(user_id, run_id, **fields)
        repo.write_log(user_id, "trace", f"Run started ({mode})", run_id=run_id, agent="planner")
        if stopped := stop_if_cancelled():
            status = "cancelled"
            return stopped

        log.info(
            "run started",
            extra={
                "mode": mode,
                "model": model,
                "researcher_model": researcher_model,
                "planner_model": planner_model,
            },
        )

        stage = "focus"
        facts = performance_facts(repo, user_id, prices)
        strategy = str(account.get("strategy") or "")
        with span(
            "choose focus", model=planner_model, trace_kind="step", trace_name="Choose research focus"
        ) as focus_step:
            try:
                focus = asyncio.run(decide_focus(mode, strategy, facts_text(facts), user_id, run_id, planner_model))
            except Exception as e:  # noqa: BLE001 - fall back to a focus chosen in code
                error_type, error = classify_error(e)
                focus_step.update(outcome="fallback", error_type=error_type, error=error)
                focus = _default_focus(mode, [p.symbol for p in facts.positions])
        repo.write_log(user_id, "trace", "Chose what to research", run_id=run_id, agent="planner")
        if stopped := stop_if_cancelled():
            status = "cancelled"
            return stopped
        repo.update_run(user_id, run_id, focus=focus.model_dump(), agent="researcher")

        stage = "research"
        research_payload = ResearchRequest(
            user_id=user_id,
            run_id=run_id,
            request=_research_request(focus, mode),
            model=researcher_model,
            purpose="initial",
            parent_span_id=current_span_id(),
        ).model_dump()
        try:
            research = ResearchResponse.model_validate(
                deps.invoke(settings.researcher_function, research_payload, RESEARCHER_LAMBDA_TIMEOUT_S + 10)
            )
        except Exception as e:  # noqa: BLE001 - recorded as a failed research step
            research = ResearchResponse(
                ok=False, error=f"{type(e).__name__}: {str(e)[:200]}", error_type=_error_type(e)
            )
        tokens += research.tokens
        if stopped := stop_if_cancelled(tokens=tokens, duration_s=round(time.time() - t0, 1)):
            status = "cancelled"
            return stopped
        if not research.ok or research.brief is None:
            status = "research_failed"
            repo.finish_run(
                user_id,
                run_id,
                success=False,
                next_mode=None,
                status=status,
                error=research.error or "research returned no brief",
                error_type=research.error_type or "no_brief",
                tokens=tokens,
                duration_s=round(time.time() - t0, 1),
            )
            repo.write_log(user_id, "trace", "Research failed; no trades this run", run_id=run_id, agent="planner")
            return {"run_id": run_id, "status": status}
        repo.update_run(user_id, run_id, brief=research.brief.model_dump(), agent="trader")

        stage = "trade"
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
            parent_span_id=current_span_id(),
        ).model_dump(mode="json")
        trader = TraderResponse.model_validate(
            deps.invoke(settings.trader_function, trader_payload, int(min(remaining, TRADER_LAMBDA_TIMEOUT_S + 10)))
        )
        tokens += trader.tokens
        if stopped := stop_if_cancelled(tokens=tokens, duration_s=round(time.time() - t0, 1)):
            status = "cancelled"
            return stopped
        stage = "save"
        try:
            repo.record_value(user_id, portfolio_value(repo.get_account(user_id), prices), reason="run_end")
        except Exception as e:  # noqa: BLE001 - the chart point is not critical
            log.warning("could not save the portfolio value point", extra={"error_type": type(e).__name__})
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
                error_type=trader.error_type or "unexpected",
                trades=trader.trades,
                tokens=tokens,
                duration_s=round(time.time() - t0, 1),
            )
            repo.write_log(user_id, "trace", "Trader failed; see the run for the error", run_id=run_id, agent="planner")
        return {"run_id": run_id, "status": status}
    except Exception as e:  # noqa: BLE001 - always save a final status
        try:
            if stop_if_cancelled(tokens=tokens, duration_s=round(time.time() - t0, 1)):
                status = "cancelled"  # the step failed because the user stopped it
                return {"run_id": run_id, "status": status}
        except Exception:  # noqa: BLE001 - fall through and record the failure
            log.warning("could not check whether the run was cancelled", exc_info=True)
        status = "failed"
        log.error("run failed", exc_info=True, extra={"stage": stage, "error_type": _error_type(e)})
        try:
            repo.finish_run(
                user_id,
                run_id,
                success=False,
                next_mode=None,
                status=status,
                error=f"{stage} step: {type(e).__name__}: {str(e)[:300]}",
                error_type=_error_type(e),
                tokens=tokens,
                duration_s=round(time.time() - t0, 1),
            )
            repo.write_log(user_id, "trace", f"Run failed in the {stage} step", run_id=run_id, agent="planner")
        except Exception:  # noqa: BLE001 - the lock is still released below
            log.error("could not save the failed run", exc_info=True)
        return {"run_id": run_id, "status": status}
    finally:
        locks.release(user_id, "run", run_id)
        if status in ("failed", "research_failed"):
            emit_metric("FailedRuns", 1, Service="planner")
        log.info(
            "run finished",
            extra={"status": status, "tokens": tokens, "duration_s": round(time.time() - t0, 1)},
        )


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    started = time.time()
    keys = ("user_id", "trigger", "run_id", "parent_span_id", "mode")
    parsed = PlannerEvent.model_validate({k: event.get(k) for k in keys if event.get(k)})
    repo = Repository()
    setup_tracing(repo)
    with log_context(lambda_request_id=getattr(context, "aws_request_id", None)):
        return run_planner(parsed, PlannerDeps(repo=repo, settings=get_settings(), started=started))

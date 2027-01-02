"""Portfolio Manager HTTP API (FastAPI, run on Lambda through Mangum).

Every route except /api/health needs a verified Clerk token, and every query is
limited to the user in that token.

Each request gets a request ID (API Gateway's, or a new one locally) that is returned in
the X-Request-ID header and added to every log line written while it runs, plus one
access line with the route, status and duration. An unexpected error is logged with its
traceback and answered with a plain 500 that names the request ID, never the details.
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.api.deps import (
    current_user,
    get_app_settings,
    get_clerk,
    get_limiter,
    get_memory,
    get_prices,
    get_repo,
    get_schedules,
    get_strategy_guard,
)
from backend.shared.auth import Principal
from backend.shared.clerk import ClerkClient
from backend.shared.config import (
    DEFAULT_MODEL,
    INITIAL_BALANCE,
    MAX_STARTING_CASH,
    MAX_STRATEGY_CHARS,
    MIN_STARTING_CASH,
    MODEL_LABELS,
    MODEL_PROVIDERS,
    PREMIUM_ONLY_MODELS,
    SCHEDULE_NEEDS_PREMIUM,
    Settings,
    allowed_models,
    starting_balance,
    user_models,
    user_planner_model,
)
from backend.shared.db import AccountMissing, Repository, new_id
from backend.shared.invoke import invoke_async
from backend.shared.limits import RUN_LOCK_SECONDS, LimitExceeded, Locks, RateLimiter
from backend.shared.market_data import PriceService
from backend.shared.market_hours import is_market_open, next_open
from backend.shared.memory_store import MemoryStore
from backend.shared.models import Mode
from backend.shared.money import iso, money, utc_now
from backend.shared.observability import emit_metric, log_context, new_span_id, setup_logging
from backend.shared.plans import is_premium
from backend.shared.run_trace import trace_view
from backend.shared.schedules import PRESETS, ScheduleConfig, ScheduleManager
from backend.shared.strategy_guard import GUARD_UNAVAILABLE, GuardUnavailable, GuardVerdict
from backend.shared.styles import STYLES, style_list

LOG_COLORS = {
    "trace": "#87CEEB",
    "agent": "#00dddd",
    "function": "#00dd00",
    "generation": "#dddd00",
    "response": "#aa00dd",
    "account": "#dd0000",
    "mcp_tools": "#209dd7",
}
DEFAULT_LOG_COLOR = "#87CEEB"
ACTIVE_STATUSES = {"queued", "running"}
AGENT_IDS = {"planner", "researcher", "trader"}
STALE_RUN_SECONDS = RUN_LOCK_SECONDS + 5 * 60  # longer than the run lock, which outlives any run

log = setup_logging()
app = FastAPI(title="Portfolio Manager API", docs_url=None, redoc_url=None, openapi_url=None)


def _request_id(request: Request) -> str:
    event = request.scope.get("aws.event") or {}
    request_id = (event.get("requestContext") or {}).get("requestId") if isinstance(event, dict) else None
    return str(request_id or secrets.token_hex(8))


@app.middleware("http")
async def observe(request: Request, call_next: Any) -> Any:
    """Request ID, access log, catch-all error handling and response headers."""
    request_id = _request_id(request)
    started = time.monotonic()
    with log_context(request_id=request_id, component="api", span_id=new_span_id()):
        try:
            response = await call_next(request)
        except Exception:
            log.error("unhandled error", exc_info=True, extra={"method": request.method, "path": request.url.path})
            emit_metric("ApiErrors", 1, Service="api")
            response = JSONResponse(
                status_code=500, content={"detail": f"Something went wrong. Reference: {request_id}"}
            )
        status = response.status_code
        route = getattr(request.scope.get("route"), "path", None) or request.url.path
        level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.INFO
        log.log(
            level,
            "request",
            extra={
                "method": request.method,
                "route": route,
                "status_code": status,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "user": getattr(request.state, "user_ref", None),
            },
        )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Request-ID"] = request_id
    return response


@app.exception_handler(LimitExceeded)
async def limit_handler(request: Request, exc: LimitExceeded) -> JSONResponse:
    log.warning("rate limit reached", extra={"limit": exc.name or "named", "retry_after": exc.retry_after})
    emit_metric("RateLimited", 1, Service="api")
    return JSONResponse(status_code=429, content={"detail": str(exc)}, headers={"Retry-After": str(exc.retry_after)})


@app.exception_handler(AccountMissing)
async def missing_handler(_request: Request, _exc: AccountMissing) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Account not set up yet"})


def _num(value: Any) -> float | None:
    """JSON numbers for display. Amounts are stored and calculated as Decimal."""
    return float(value) if value is not None else None


def _is_stale(run: dict[str, Any], now: datetime | None = None) -> bool:
    """A queued or running run with no progress for longer than any run can take: its worker died
    (a Lambda timeout, or the local server stopped). Its lock has expired, so it blocks nothing."""
    stamp = run.get("started_at") or run.get("queued_at") or run.get("created_at")
    try:
        started = datetime.fromisoformat(str(stamp))
    except ValueError:
        return False
    return ((now or utc_now()) - started).total_seconds() > STALE_RUN_SECONDS


def _active_run(repo: Repository, user_id: str) -> dict[str, Any] | None:
    for run in repo.list_runs(user_id, limit=3):
        if run.get("status") in ACTIVE_STATUSES and not _is_stale(run):
            return {"run_id": run["run_id"], "status": run["status"], "mode": run.get("mode")}
    return None


def _close_stale_runs(repo: Repository, user_id: str) -> None:
    """Mark runs that never finished as failed, so the history stops showing them as in progress."""
    for run in repo.list_runs(user_id, limit=3):
        if run.get("status") in ACTIVE_STATUSES and _is_stale(run):
            log.warning("closing a run that never finished", extra={"run_id": run["run_id"]})
            repo.update_run(
                user_id,
                run["run_id"],
                status="failed",
                finished_at=iso(),
                error="The run stopped without finishing (no update for 20 minutes).",
                error_type="stale",
            )


# ----------------------------------------------------------------------------- public


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# ----------------------------------------------------------------------------- profile


@app.post("/api/me")
def me(user: Principal = Depends(current_user), repo: Repository = Depends(get_repo)) -> dict[str, Any]:
    """Called after every sign-in. Creates the user's one account the first time only."""
    created = repo.ensure_account(user.user_id)
    account = repo.get_account(user.user_id)
    return {"created": created, "onboarded": bool(account.get("onboarded")), "style": account.get("style")}


@app.get("/api/styles")
def styles(_user: Principal = Depends(current_user)) -> list[dict[str, str]]:
    return style_list()


class OnboardingBody(BaseModel):
    style: Literal["patience", "bold", "systematic", "crypto"]
    # Whole dollars of simulated cash to start with; checked below so the message is readable.
    starting_cash: int | None = None


@app.post("/api/onboarding")
def onboarding(
    body: OnboardingBody,
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    prices: PriceService = Depends(get_prices),
) -> dict[str, Any]:
    cash = body.starting_cash if body.starting_cash is not None else int(INITIAL_BALANCE)
    if not MIN_STARTING_CASH <= cash <= MAX_STARTING_CASH:
        raise HTTPException(
            status_code=422,
            detail=f"Choose a starting amount between ${MIN_STARTING_CASH:,} and ${MAX_STARTING_CASH:,}",
        )
    repo.ensure_account(user.user_id)
    if not repo.onboard(user.user_id, body.style, STYLES[body.style]["strategy"], Decimal(cash)):
        raise HTTPException(status_code=409, detail="A starting style was already chosen")
    repo.record_value(user.user_id, starting_balance(repo.get_account(user.user_id)), reason="start")
    return {"onboarded": True, "style": body.style, "starting_cash": cash}


# ----------------------------------------------------------------------------- dashboard


@app.get("/api/market")
def market(_user: Principal = Depends(current_user), prices: PriceService = Depends(get_prices)) -> dict[str, Any]:
    simulator = prices.source == "simulator"
    return {"source": prices.source, "is_market_open": is_market_open(simulator), "next_open": next_open()}


@app.get("/api/portfolio")
def portfolio(
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    prices: PriceService = Depends(get_prices),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    from backend.shared.portfolio import value_holdings

    account = repo.get_account(user.user_id)
    valued = value_holdings(account, prices)
    value = Decimal(valued["portfolio_value"])
    start = starting_balance(account)
    premium = is_premium(user)
    model, researcher_model = user_models(account, settings, premium=premium)
    planner_model = user_planner_model(account, settings, premium=premium)
    simulator = prices.source == "simulator"
    return {
        "onboarded": bool(account.get("onboarded")),
        "style": account.get("style"),
        "model": model,
        "model_label": MODEL_LABELS.get(model, model),
        "researcher_model": researcher_model,
        "researcher_model_label": MODEL_LABELS.get(researcher_model, researcher_model),
        "planner_model": planner_model,
        "planner_model_label": MODEL_LABELS.get(planner_model, planner_model),
        "cash": _num(valued["cash"]),
        "portfolio_value": _num(value),
        "starting_cash": _num(start),
        "pnl": _num(money(value - start)),
        "total_return_pct": _num(((value - start) / start * 100).quantize(Decimal("0.01"))),
        "holdings": [{k: (_num(v) if isinstance(v, Decimal) else v) for k, v in h.items()} for h in valued["holdings"]],
        "prices_unavailable": valued["prices_unavailable"],
        "time_series": [{"t": p["ts"], "value": _num(p["value"])} for p in repo.value_history(user.user_id)],
        "strategy": account.get("strategy") or "",
        "strategy_version": int(account.get("strategy_version") or 0),
        "latest_appraisal": account.get("latest_appraisal") or "",
        "next_mode": account.get("next_mode") or "trade",
        "market": {
            "source": prices.source,
            "is_market_open": is_market_open(simulator),
            "run_now_when_closed": settings.run_now_when_market_is_closed,
        },
        "active_run": _active_run(repo, user.user_id),
    }


@app.get("/api/trades")
def trades(
    limit: int = Query(default=30, ge=1, le=200),
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
) -> list[dict[str, Any]]:
    rows = repo.list_trades(user.user_id, limit=limit)
    return [
        {
            "trade_id": t["trade_id"],
            "symbol": t["symbol"],
            "side": t["side"],
            "quantity": int(t["quantity"]),
            "price": _num(t["price"]),
            "total": _num(t["total"]),
            "realized_pnl": _num(t.get("realized_pnl")),
            "rationale": t["rationale"],
            "timestamp": t["timestamp"],
            "run_id": t.get("run_id"),
        }
        for t in reversed(rows)
    ]


@app.get("/api/activity")
def activity(
    last_n: int = Query(default=40, ge=1, le=200),
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
) -> dict[str, Any]:
    logs = [
        {
            "datetime": row["datetime"],
            "type": row["type"],
            "message": row["message"],
            "color": LOG_COLORS.get(row["type"], DEFAULT_LOG_COLOR),
            "run_id": row.get("run_id"),
        }
        for row in repo.read_logs(user.user_id, last_n)
    ]
    return {"logs": logs, "active_run": _active_run(repo, user.user_id)}


@app.delete("/api/activity")
def clear_activity(user: Principal = Depends(current_user), repo: Repository = Depends(get_repo)) -> dict[str, Any]:
    """Deletes the user's activity log. Trades, holdings, value history, strategies and the run
    history stay. Refused while a run works, so its live feed in the Run now window isn't cut."""
    if Locks(repo).holder(user.user_id, "run") or _active_run(repo, user.user_id):
        raise HTTPException(status_code=409, detail="Wait for the current run to finish")
    repo.clear_logs(user.user_id)
    log.info("activity log cleared")
    return {"cleared": True}


class StrategyEditBody(BaseModel):
    strategy: str = Field(min_length=1, max_length=MAX_STRATEGY_CHARS)
    note: str = Field(default="", max_length=200)


@app.put("/api/strategy")
def edit_strategy(
    body: StrategyEditBody,
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    prices: PriceService = Depends(get_prices),
    guard: Callable[[str], GuardVerdict] = Depends(get_strategy_guard),
) -> dict[str, Any]:
    """The user rewrites their strategy. It becomes a new version (source "user_edit") that the
    trader follows from the next run. Refused while a run works, so a run never switches strategy
    halfway or overwrites the user's edit with its own. The text must pass the guardrails
    (shared/strategy_guard.py) first; if they can't be checked, nothing is saved (fail closed)."""
    from backend.shared.portfolio import portfolio_value

    text = body.strategy.strip()
    if not text:
        raise HTTPException(status_code=422, detail="The strategy can't be empty")
    account = repo.get_account(user.user_id)
    if not account.get("onboarded"):
        raise HTTPException(status_code=409, detail="Pick a starting style first")
    if text == (account.get("strategy") or "").strip():
        raise HTTPException(status_code=409, detail="The strategy is the same as the current one")
    if Locks(repo).holder(user.user_id, "run") or _active_run(repo, user.user_id):
        raise HTTPException(status_code=409, detail="Wait for the current run to finish")
    try:
        verdict = guard(text)
    except GuardUnavailable:
        raise HTTPException(status_code=503, detail=GUARD_UNAVAILABLE) from None
    if not verdict.allowed:
        raise HTTPException(status_code=422, detail=verdict.user_message())
    note = " ".join(body.note.split())
    reason = f"Edited by the user: {note}" if note else "Edited by the user"
    version = repo.change_strategy(
        user.user_id, text, reason, None, portfolio_value(account, prices), source="user_edit"
    )
    repo.write_log(user.user_id, "account", f"You changed the strategy (v{version})")
    log.info("strategy edited by the user", extra={"version": version})
    return {"version": version}


@app.get("/api/strategy")
def strategy(user: Principal = Depends(current_user), repo: Repository = Depends(get_repo)) -> dict[str, Any]:
    account = repo.get_account(user.user_id)
    history = [
        {
            "version": int(s["version"]),
            "strategy": s["strategy"],
            "reason": s.get("reason") or "",
            "run_id": s.get("run_id"),
            "created_at": s["created_at"],
            "portfolio_value": _num(s.get("portfolio_value")),
            "source": s.get("source", "trader"),
        }
        for s in repo.strategy_history(user.user_id)
    ]
    return {
        "current": account.get("strategy") or "",
        "version": int(account.get("strategy_version") or 0),
        "history": list(reversed(history)),
    }


# ----------------------------------------------------------------------------- runs


class RunNowBody(BaseModel):
    # The mode for this run only. Left out, the run uses the account's next_mode. Either way the
    # account's next_mode flips after a successful run from the mode that ran; the pick is not saved.
    mode: Mode | None = None


@app.post("/api/runs", status_code=202)
def run_now(
    body: RunNowBody | None = None,
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    limiter: RateLimiter = Depends(get_limiter),
    settings: Settings = Depends(get_app_settings),
    prices: PriceService = Depends(get_prices),
) -> dict[str, Any]:
    """Starts a run and returns at once with its ID. The Planner does the work.

    With RUN_NOW_WHEN_MARKET_IS_CLOSED on (the default), Run now goes ahead when the market is
    closed and the Trader uses the latest prices the data source has (usually the last close)."""
    account = repo.get_account(user.user_id)
    if not account.get("onboarded"):
        raise HTTPException(status_code=409, detail="Pick a starting style first")
    _close_stale_runs(repo, user.user_id)
    if Locks(repo).holder(user.user_id, "run") or _active_run(repo, user.user_id):
        raise HTTPException(status_code=409, detail="A run is already in progress")
    # With the setting off, the Planner would skip the run at once, so say why here instead.
    if not settings.run_now_when_market_is_closed and not is_market_open(prices.source == "simulator"):
        raise HTTPException(status_code=409, detail=_market_closed_detail())
    limiter.check(user.user_id, "run_now")
    if limiter.runs_today(user.user_id) >= settings.daily_run_cap:
        raise LimitExceeded(f"Daily limit of {settings.daily_run_cap} agent runs reached.", retry_after=3600)
    run_id = new_id("r-")
    repo.put_run(user.user_id, run_id, status="queued", trigger="run_now", queued_at=iso())
    payload = {"user_id": user.user_id, "trigger": "run_now", "run_id": run_id}
    if body and body.mode:
        payload["mode"] = body.mode
    try:
        with log_context(run_id=run_id):
            invoke_async(settings.planner_function, payload)
    except Exception as e:
        log.error("could not start the run", exc_info=True, extra={"run_id": run_id})
        repo.update_run(user.user_id, run_id, status="failed", error="Could not start the run")
        raise HTTPException(status_code=503, detail="Could not start the run") from e
    return {"run_id": run_id, "status": "queued"}


def _market_closed_detail() -> str:
    """Why Run now can't start with live prices outside NYSE hours, with the next open in New York time."""
    text = "The market is closed, so the trader can't trade with live prices now."
    opens = next_open()
    if opens:
        try:
            when = datetime.fromisoformat(opens).astimezone(ZoneInfo("America/New_York"))
            hour = when.strftime("%I:%M %p").lstrip("0")
            text += f" It opens {when.strftime('%A, %b')} {when.day} at {hour} New York time."
        except ValueError:
            pass
    return text


# Failed runs keep their technical error in the run record and the logs; users see only this.
FAILED_STATUSES = frozenset({"failed", "research_failed"})
USER_SAFE_ERROR_TYPES = frozenset({"stale", "cancelled"})


def support_message(settings: Settings) -> str:
    return f"Something went wrong with this run. Please call support at {settings.support_phone}."


def _user_error(run: dict[str, Any], settings: Settings) -> str | None:
    """The error a user may see: internal details (AWS, Bedrock, tools) are replaced by a support message."""
    error = run.get("error")
    if run.get("status") in FAILED_STATUSES and run.get("error_type") not in USER_SAFE_ERROR_TYPES:
        return support_message(settings)
    return str(error) if error is not None else None


def _run_view(run: dict[str, Any], settings: Settings) -> dict[str, Any]:
    keys = (
        "run_id",
        "status",
        "agent",
        "mode",
        "trigger",
        "model",
        "researcher_model",
        "planner_model",
        "created_at",
        "started_at",
        "finished_at",
        "focus",
        "brief",
        "appraisal",
        "error",
        "error_type",
        "trades",
        "followups",
        "tokens",
        "duration_s",
    )
    out = {k: run.get(k) for k in keys}
    for k in ("trades", "followups", "tokens"):
        value = out[k]
        out[k] = int(str(value)) if value is not None else None
    out["duration_s"] = _num(out["duration_s"])
    out["error"] = _user_error(run, settings)
    return out


@app.get("/api/runs")
def runs(
    limit: int = Query(default=20, ge=1, le=100),
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    settings: Settings = Depends(get_app_settings),
) -> list[dict[str, Any]]:
    return [_run_view(r, settings) for r in repo.list_runs(user.user_id, limit)]


@app.get("/api/runs/{run_id}")
def run_detail(
    run_id: str,
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    settings: Settings = Depends(get_app_settings),
) -> Any:
    run = repo.get_run(user.user_id, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return _run_view(run, settings)


@app.get("/api/runs/{run_id}/events")
def run_events(run_id: str, user: Principal = Depends(current_user), repo: Repository = Depends(get_repo)) -> Any:
    """What each agent of one run has done so far, oldest first, for the Run now window: tool calls
    (by name only), model calls, trades and the Planner's own steps."""
    run = repo.get_run(user.user_id, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    since = str(run.get("queued_at") or run.get("created_at") or run.get("started_at") or "")
    events = [
        {
            "at": row["datetime"],
            "agent": row["agent"],
            "kind": row["type"],
            "tool": row.get("tool"),
            "phase": row.get("phase"),
            "message": row["message"],
        }
        for row in repo.read_run_logs(user.user_id, run_id, since)
        if row.get("agent") in AGENT_IDS
    ]
    return {"events": events}


@app.get("/api/runs/{run_id}/trace")
def run_trace(run_id: str, user: Principal = Depends(current_user), repo: Repository = Depends(get_repo)) -> Any:
    """The run's trace for the dashboard's Trace card: the run, its agent Lambda calls, steps, agents,
    model calls (model and tokens) and tool calls (name and server), with start offsets and durations.
    Only the signed-in user's own runs; names and timings only, never prompts or tool arguments."""
    run = repo.get_run(user.user_id, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return trace_view(run, repo.read_trace(user.user_id, run_id))


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(
    run_id: str,
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    settings: Settings = Depends(get_app_settings),
) -> Any:
    """Stops a queued or running run. The run is marked cancelled and its lock freed at once, so
    Run now works again; the agents stop at their next model or tool call (``agents/cancel.py``)."""
    run = repo.get_run(user.user_id, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.get("status") not in ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="This run has already finished")
    with log_context(run_id=run_id):
        repo.update_run(
            user.user_id,
            run_id,
            status="cancelled",
            cancel_requested=True,
            finished_at=iso(),
            error="You cancelled this run.",
            error_type="cancelled",
        )
        Locks(repo).release(user.user_id, "run", run_id)
        repo.write_log(user.user_id, "trace", "Run cancelled", run_id=run_id)
        log.info("run cancelled by the user")
    return _run_view(repo.get_run(user.user_id, run_id) or run, settings)


# ----------------------------------------------------------------------------- plans


def _model_choices(settings: Settings, premium: bool) -> list[dict[str, Any]]:
    """Every model, with whether this user may pick it, so the frontend can grey out the rest."""
    allowed = set(allowed_models(settings, premium=premium))
    shown = allowed_models(settings, premium=True)
    return [
        {
            "id": m,
            "label": MODEL_LABELS.get(m, m),
            "provider": MODEL_PROVIDERS.get(m, ""),
            "premium_only": m in PREMIUM_ONLY_MODELS,
            "allowed": m in allowed,
        }
        for m in shown
    ]


def _check_model(settings: Settings, chosen: str, premium: bool) -> None:
    if chosen in allowed_models(settings, premium=premium):
        return
    if not settings.use_many_models or chosen not in MODEL_LABELS:
        raise HTTPException(status_code=400, detail="That model is not available")
    raise HTTPException(status_code=403, detail="That model is for premium users only")


# ----------------------------------------------------------------------------- schedule


@app.get("/api/schedule")
def get_schedule(
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    account = repo.get_account(user.user_id)
    raw = account.get("schedule")
    cfg = ScheduleConfig.model_validate(raw) if raw else None
    premium = is_premium(user)
    trader_model, researcher_model = user_models(account, settings, premium=premium, scheduled=True)
    return {
        "config": cfg.model_dump() if cfg else None,
        "is_premium": premium,
        "models": _model_choices(settings, premium),
        "planner_model": user_planner_model(account, settings, premium=premium, scheduled=True),
        "trader_model": trader_model,
        "researcher_model": researcher_model,
        "next_run": cfg.next_run() if cfg else None,
        "presets": PRESETS,
        "default_minutes": settings.run_every_n_minutes,
        "min_minutes": 15,
        "runs_today": RateLimiter(repo).runs_today(user.user_id),
        "daily_cap": settings.daily_run_cap,
    }


@app.put("/api/schedule")
def put_schedule(
    body: ScheduleConfig,
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    schedules: ScheduleManager = Depends(get_schedules),
    limiter: RateLimiter = Depends(get_limiter),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    """Only premium users may set a schedule. Anyone may still delete theirs (DELETE below)."""
    if not is_premium(user):
        raise HTTPException(status_code=403, detail=SCHEDULE_NEEDS_PREMIUM)
    limiter.check(user.user_id, "schedule_change")
    repo.get_account(user.user_id)
    for chosen in (body.planner_model, body.trader_model, body.researcher_model):
        if chosen is not None:
            _check_model(settings, chosen, premium=True)
    body.updated_at = iso()
    schedules.upsert(user.user_id, body)
    repo.update_settings(user.user_id, schedule=body.model_dump())
    return {"config": body.model_dump(), "next_run": body.next_run()}


@app.delete("/api/schedule")
def delete_schedule(
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    schedules: ScheduleManager = Depends(get_schedules),
    limiter: RateLimiter = Depends(get_limiter),
) -> dict[str, Any]:
    limiter.check(user.user_id, "schedule_change")
    schedules.delete(user.user_id)
    repo.update_settings(user.user_id, schedule=None)
    return {"config": None}


# ----------------------------------------------------------------------------- settings


@app.get("/api/settings")
def get_user_settings(
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    from backend.shared.secrets import get_secret

    account = repo.get_account(user.user_id)
    premium = is_premium(user)
    trader_model, researcher_model = user_models(account, settings, premium=premium)
    return {
        "use_many_models": settings.use_many_models,
        "is_premium": premium,
        "default_model": DEFAULT_MODEL,
        "planner_model": user_planner_model(account, settings, premium=premium),
        "trader_model": trader_model,
        "researcher_model": researcher_model,
        "models": _model_choices(settings, premium),
        "pushover_configured": bool(account.get("pushover_user_key")),
        "push_available": bool(get_secret("PUSHOVER_TOKEN")),
    }


class SettingsBody(BaseModel):
    planner_model: str | None = None
    trader_model: str | None = None
    researcher_model: str | None = None
    pushover_user_key: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9]*$")


@app.put("/api/settings")
def put_user_settings(
    body: SettingsBody,
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    settings: Settings = Depends(get_app_settings),
    limiter: RateLimiter = Depends(get_limiter),
) -> dict[str, Any]:
    limiter.check(user.user_id, "settings_change")
    fields: dict[str, Any] = {}
    premium = is_premium(user)
    for role in ("planner_model", "trader_model", "researcher_model"):
        chosen = getattr(body, role)
        if chosen is not None:
            _check_model(settings, chosen, premium)
            fields[role] = chosen
    if body.pushover_user_key is not None:
        fields["pushover_user_key"] = body.pushover_user_key
    if fields:
        repo.update_settings(user.user_id, **fields)
    return {"saved": sorted(fields)}


class ConfirmBody(BaseModel):
    confirm: str


def _refuse_while_running(repo: Repository, user_id: str) -> None:
    """409 while a run holds the lock or is queued (its Planner may not have taken the lock yet)."""
    if Locks(repo).holder(user_id, "run") or _active_run(repo, user_id):
        raise HTTPException(status_code=409, detail="Wait for the current run to finish")


@app.post("/api/account/reset")
def reset_account(
    body: ConfirmBody,
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    memory: MemoryStore = Depends(get_memory),
    limiter: RateLimiter = Depends(get_limiter),
) -> dict[str, Any]:
    if body.confirm != "RESET":
        raise HTTPException(status_code=400, detail='Type "RESET" to confirm')
    limiter.check(user.user_id, "reset")
    _refuse_while_running(repo, user.user_id)
    repo.reset_account(user.user_id)
    memory.delete_all(user.user_id)
    return {"reset": True}


@app.delete("/api/account")
def delete_account(
    body: ConfirmBody,
    user: Principal = Depends(current_user),
    repo: Repository = Depends(get_repo),
    memory: MemoryStore = Depends(get_memory),
    schedules: ScheduleManager = Depends(get_schedules),
    clerk: ClerkClient = Depends(get_clerk),
) -> dict[str, Any]:
    """Removes the schedule, all data, the memory and the Clerk user. Refused while a run works: its
    agents would write run records, activity lines and a memory file again after the delete, for an
    account the daily cleanup no longer knows about, so they would never be removed."""
    if body.confirm != "DELETE":
        raise HTTPException(status_code=400, detail='Type "DELETE" to confirm')
    _refuse_while_running(repo, user.user_id)
    schedules.delete(user.user_id)
    repo.delete_user(user.user_id)
    memory.delete_all(user.user_id)
    if not clerk.delete_user(user.user_id):
        raise HTTPException(status_code=502, detail="Your data was deleted, but the sign-in account could not be")
    return {"deleted": True}

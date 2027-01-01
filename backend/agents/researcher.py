"""Researcher Lambda: Fetch, Tavily (tavily_search only) and Memory. Returns a short brief.

Called by the Planner for the run's first research, and by the Trader for follow-up
questions (at most MAX_FOLLOWUP_RESEARCH per run). The user's memory file is locked for the whole call, so research
steps for one user never overlap.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agents import Agent, ModelSettings

from backend.agents.cancel import CancelHooks, RunCancelled
from backend.agents.common import (
    classify_error,
    resolve_model,
    run_config,
    run_with_servers,
    setup_tracing,
    total_tokens,
)
from backend.agents.mcp_config import researcher_servers
from backend.agents.templates import researcher_instructions
from backend.shared.config import MODEL_CALL_TIMEOUT_S, RESEARCHER_AGENT_TIMEOUT_S
from backend.shared.db import Repository
from backend.shared.memory_store import MemoryStore
from backend.shared.models import ResearchBrief, ResearchRequest, ResearchResponse
from backend.shared.observability import log_context, setup_logging, span, trace_to, user_ref
from backend.shared.run_trace import RunTraceRecorder

log = setup_logging()

ServerFactory = Callable[[Path], list[Any]]


async def research(
    req: ResearchRequest,
    repo: Repository,
    memory: MemoryStore,
    server_factory: ServerFactory = researcher_servers,
    timeout_s: float = RESEARCHER_AGENT_TIMEOUT_S,
) -> ResearchResponse:
    with (
        log_context(run_id=req.run_id, user=user_ref(req.user_id), component="researcher", purpose=req.purpose),
        trace_to(RunTraceRecorder(repo, req.user_id, req.run_id)),
        span(
            "research",
            parent_span_id=req.parent_span_id,
            model=req.model,
            trace_kind="step",
            trace_name="Initial research" if req.purpose == "initial" else "Follow-up research",
        ) as step,
    ):
        resp = await _research(req, repo, memory, server_factory, timeout_s)
        step.update(tokens=resp.tokens, outcome="ok" if resp.ok else "failed", error_type=resp.error_type)
        if resp.brief is not None:
            step.update(findings=len(resp.brief.findings), sources=len(resp.brief.sources))
        return resp


async def _research(
    req: ResearchRequest,
    repo: Repository,
    memory: MemoryStore,
    server_factory: ServerFactory,
    timeout_s: float,
) -> ResearchResponse:
    started = time.monotonic()
    owner = f"{req.run_id}:{secrets.token_hex(4)}"
    tokens = 0
    brief: ResearchBrief | None = None
    try:
        try:
            with memory.session(req.user_id, owner) as handle:
                brief, tokens = await _run_researcher(req, repo, handle.path, server_factory, timeout_s)
        except Exception as e:  # noqa: BLE001 - see below
            if brief is None:
                raise
            # The brief is done; only saving the memory file failed (an upload conflict, an integrity
            # check, S3). Keep the brief so the run can still trade; only this call's notes are lost.
            error_type, error = classify_error(e)
            log.warning(
                "research notes not saved; the brief is kept",
                exc_info=True,
                extra={"error_type": error_type, "error": error},
            )
        return ResearchResponse(ok=True, brief=brief, duration_s=round(time.monotonic() - started, 1), tokens=tokens)
    except RunCancelled:
        error_type, error = "cancelled", "the run was cancelled"
        log.info("research stopped: the run was cancelled")
    except TimeoutError:
        error_type, error = "timeout", f"research timed out after {int(timeout_s)} s"
        log.warning("research timed out", extra={"error_type": error_type, "timeout_s": int(timeout_s)})
    except Exception as e:  # noqa: BLE001 - reported to the caller as a failed step
        error_type, error = classify_error(e)
        log.warning("research failed", exc_info=True, extra={"error_type": error_type})
    return ResearchResponse(
        ok=False,
        error=error,
        error_type=error_type,
        duration_s=round(time.monotonic() - started, 1),
        tokens=tokens,
    )


async def _run_researcher(
    req: ResearchRequest, repo: Repository, memory_path: Path, server_factory: ServerFactory, timeout_s: float
) -> tuple[ResearchBrief, int]:
    """One Researcher agent run against the user's local memory file. Returns (brief, tokens)."""

    def make_agent(servers: list[Any]) -> Agent[Any]:
        return Agent(
            name="Researcher",
            instructions=researcher_instructions(),
            model=resolve_model("researcher", req.model),
            mcp_servers=servers,
            output_type=ResearchBrief,
            model_settings=ModelSettings(parallel_tool_calls=False, timeout=MODEL_CALL_TIMEOUT_S),
        )

    result = await run_with_servers(
        make_agent,
        server_factory(memory_path),
        req.request,
        run_config(f"research-{req.purpose}", req.user_id, req.run_id),
        timeout_s,
        CancelHooks(repo, req.user_id, req.run_id),
    )
    return result.final_output_as(ResearchBrief), total_tokens(result)


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    req = ResearchRequest.model_validate(event)
    repo = Repository()
    setup_tracing(repo)
    with log_context(lambda_request_id=getattr(context, "aws_request_id", None)):
        resp = asyncio.run(research(req, repo, MemoryStore(repo)))
    return resp.model_dump(mode="json")

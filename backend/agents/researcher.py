"""Researcher Lambda: Fetch, Tavily (tavily_search only) and Memory. Returns a short brief.

Called by the Planner for the run's first research, and by the Trader for up to two
follow-up questions. The user's memory file is locked for the whole call, so research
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

from backend.agents.common import resolve_model, run_config, run_with_servers, setup_tracing, total_tokens
from backend.agents.mcp_config import researcher_servers
from backend.agents.templates import researcher_instructions
from backend.shared.config import MODEL_CALL_TIMEOUT_S, RESEARCHER_AGENT_TIMEOUT_S
from backend.shared.db import Repository
from backend.shared.memory_store import MemoryStore
from backend.shared.models import ResearchBrief, ResearchRequest, ResearchResponse
from backend.shared.observability import setup_logging, user_ref

log = setup_logging()

ServerFactory = Callable[[Path], list[Any]]


async def research(
    req: ResearchRequest,
    repo: Repository,
    memory: MemoryStore,
    server_factory: ServerFactory = researcher_servers,
    timeout_s: float = RESEARCHER_AGENT_TIMEOUT_S,
) -> ResearchResponse:
    started = time.monotonic()
    owner = f"{req.run_id}:{secrets.token_hex(4)}"
    tokens = 0
    try:
        with memory.session(req.user_id, owner) as handle:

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
                server_factory(handle.path),
                req.request,
                run_config(f"research-{req.purpose}", req.user_id, req.run_id),
                timeout_s,
            )
            tokens = total_tokens(result)
            brief = result.final_output_as(ResearchBrief)
        return ResearchResponse(ok=True, brief=brief, duration_s=round(time.monotonic() - started, 1), tokens=tokens)
    except TimeoutError:
        error = f"research timed out after {int(timeout_s)} s"
    except Exception as e:  # noqa: BLE001 - reported to the caller as a failed step
        error = f"{type(e).__name__}: {str(e)[:300]}"
    log.warning("research failed", extra={"run_id": req.run_id, "user": user_ref(req.user_id), "error": error})
    return ResearchResponse(ok=False, error=error, duration_s=round(time.monotonic() - started, 1), tokens=tokens)


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    req = ResearchRequest.model_validate(event)
    repo = Repository()
    setup_tracing(repo)
    resp = asyncio.run(research(req, repo, MemoryStore(repo)))
    log.info(
        "research finished",
        extra={
            "run_id": req.run_id,
            "user": user_ref(req.user_id),
            "duration_s": resp.duration_s,
            "tokens": resp.tokens,
            "status": "ok" if resp.ok else "failed",
        },
    )
    return resp.model_dump(mode="json")

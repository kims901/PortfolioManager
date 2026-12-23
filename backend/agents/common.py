"""Shared agent plumbing: model lookup (with a test/local override), tracing setup and timed runs."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any, cast

from agents import Agent, RunConfig, Runner, add_trace_processor, set_tracing_export_api_key
from agents.mcp import MCPServer

from backend.shared.config import MAX_TURNS
from backend.shared.db import Repository
from backend.shared.llm import configure_default_client, get_model
from backend.shared.observability import ActivityLogTracer
from backend.shared.secrets import get_secret

# role -> factory(model_name) -> Model. Set only by tests and the local mock cycle.
_model_override: Callable[[str, str], Any] | None = None
_tracing_ready = False


def set_model_override(factory: Callable[[str, str], Any] | None) -> None:
    global _model_override
    _model_override = factory


def resolve_model(role: str, model_name: str) -> Any:
    if _model_override is not None:
        return _model_override(role, model_name)
    return get_model(model_name)


def setup_tracing(repo: Repository) -> None:
    global _tracing_ready
    if _tracing_ready:
        return
    configure_default_client()
    key = get_secret("OPENAI_API_KEY")
    if key:
        set_tracing_export_api_key(key)
    add_trace_processor(ActivityLogTracer(repo))
    _tracing_ready = True


def run_config(workflow: str, user_id: str, run_id: str) -> RunConfig:
    return RunConfig(
        workflow_name=workflow,
        trace_metadata={"user_id": user_id, "run_id": run_id},
        trace_include_sensitive_data=False,
    )


async def run_with_servers(
    agent_factory: Callable[[list[MCPServer]], Agent[Any]],
    servers: list[MCPServer],
    message: str,
    config: RunConfig,
    timeout_s: float,
) -> Any:
    """Start the MCP servers, run the agent with a hard time limit, and always stop the servers."""
    async with AsyncExitStack() as stack:
        started: list[Any] = [await stack.enter_async_context(cast(Any, s)) for s in servers]
        agent = agent_factory(started)
        return await asyncio.wait_for(Runner.run(agent, message, max_turns=MAX_TURNS, run_config=config), timeout_s)


def total_tokens(result: Any) -> int:
    try:
        return int(result.context_wrapper.usage.total_tokens)
    except Exception:  # noqa: BLE001
        return 0

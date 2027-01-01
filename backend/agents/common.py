"""Shared agent plumbing: model lookup (with a test/local override), tracing setup, timed runs
and sorting agent errors into a few kinds that the logs and run records show."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any, cast

import openai
from agents import (
    Agent,
    RunConfig,
    RunHooks,
    Runner,
    add_trace_processor,
    set_trace_processors,
    set_tracing_export_api_key,
)
from agents.exceptions import (
    InputGuardrailTripwireTriggered,
    MaxTurnsExceeded,
    ModelBehaviorError,
    OutputGuardrailTripwireTriggered,
    UserError,
)
from agents.mcp import MCPServer
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ProfileNotFound,
    ReadTimeoutError,
)

from backend.shared.config import MAX_TURNS
from backend.shared.db import Repository
from backend.shared.llm import get_model
from backend.shared.observability import ActivityLogTracer, StructuredLogTracer, current_span_id, log, redact
from backend.shared.run_trace import RunTraceProcessor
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
    """Our three trace processors always run (activity log in DynamoDB, JSON logs, the run's trace
    for the dashboard's Trace card). Traces also go to the OpenAI Traces page only when an
    OPENAI_API_KEY is set; models never need that key."""
    global _tracing_ready
    if _tracing_ready:
        return
    key = get_secret("OPENAI_API_KEY")
    if key:
        set_tracing_export_api_key(key)
        add_trace_processor(ActivityLogTracer(repo))
        add_trace_processor(StructuredLogTracer())
        add_trace_processor(RunTraceProcessor())
    else:
        # Replace the SDK's default exporter, which would only warn about a missing key.
        set_trace_processors([ActivityLogTracer(repo), StructuredLogTracer(), RunTraceProcessor()])
    _tracing_ready = True


def agent_for_workflow(workflow: str) -> str:
    """Which of the three agents a workflow belongs to, for the Run now window's activity feed."""
    if workflow == "plan":
        return "planner"
    if workflow.startswith("research"):
        return "researcher"
    return "trader"


def run_config(workflow: str, user_id: str, run_id: str) -> RunConfig:
    """group_id puts every agent trace of one run (plan, research, follow-ups, trade) in one
    group (on the OpenAI Traces page, when trace export is on); span_id links the trace to the step in our own logs."""
    metadata = {"user_id": user_id, "run_id": run_id, "agent": agent_for_workflow(workflow)}
    span_id = current_span_id()
    if span_id:
        metadata["span_id"] = span_id
    return RunConfig(
        workflow_name=workflow,
        group_id=run_id,
        trace_metadata=metadata,
        trace_include_sensitive_data=False,
    )


class ToolServerError(RuntimeError):
    """An MCP server could not be started, so the agent never ran."""


# Bedrock error codes (botocore ClientError) -> error_type
_BEDROCK_ERRORS = {
    "ThrottlingException": "model_rate_limited",
    "ServiceQuotaExceededException": "model_rate_limited",
    "TooManyRequestsException": "model_rate_limited",
    "ModelTimeoutException": "timeout",
    "ServiceUnavailableException": "model_unreachable",
    "ModelNotReadyException": "model_unreachable",
    "AccessDeniedException": "model_auth",
    "UnrecognizedClientException": "model_auth",
    "ExpiredTokenException": "model_auth",
}


def classify_error(e: BaseException) -> tuple[str, str]:
    """Return (error_type, short message) for an agent failure. error_type is one of:
    timeout, max_turns, model_output, guardrail, model_rate_limited, model_unreachable,
    model_auth, model_api_error, tool_server_error, setup_error, unexpected."""
    message = redact(str(e))[:300]
    if isinstance(e, TimeoutError | openai.APITimeoutError | ReadTimeoutError | ConnectTimeoutError):
        return "timeout", message or "timed out"
    if isinstance(e, MaxTurnsExceeded):
        return "max_turns", message
    if isinstance(e, ModelBehaviorError):
        return "model_output", message
    if isinstance(e, InputGuardrailTripwireTriggered | OutputGuardrailTripwireTriggered):
        return "guardrail", type(e).__name__
    if isinstance(e, ClientError):
        code = str(e.response.get("Error", {}).get("Code", "ClientError"))
        kind = _BEDROCK_ERRORS.get(code, "model_api_error")
        if kind == "model_auth":
            # Never echo auth details. AccessDenied usually means a missing IAM permission or
            # a model whose first-use subscription isn't done (see docs/DEPLOYMENT.md).
            return kind, f"Bedrock {code}"
        return kind, f"Bedrock {code}: {message}"
    if isinstance(e, NoCredentialsError | ProfileNotFound):
        return "model_auth", f"Bedrock: {type(e).__name__} (no AWS credentials for Bedrock)"
    if isinstance(e, EndpointConnectionError):
        return "model_unreachable", message
    if isinstance(e, BotoCoreError):
        return "model_api_error", f"{type(e).__name__}: {message}"
    if isinstance(e, openai.RateLimitError):
        return "model_rate_limited", message
    if isinstance(e, openai.APIConnectionError):
        return "model_unreachable", message
    if isinstance(e, openai.AuthenticationError | openai.PermissionDeniedError):
        return "model_auth", type(e).__name__  # never echo auth details
    if isinstance(e, openai.APIStatusError):
        return "model_api_error", f"HTTP {e.status_code}: {message}"
    if isinstance(e, ToolServerError):
        return "tool_server_error", message
    if isinstance(e, UserError):
        return "setup_error", message
    return "unexpected", f"{type(e).__name__}: {message}"


async def run_with_servers(
    agent_factory: Callable[[list[MCPServer]], Agent[Any]],
    servers: list[MCPServer],
    message: str,
    config: RunConfig,
    timeout_s: float,
    hooks: RunHooks[Any] | None = None,
    max_turns: int = MAX_TURNS,
) -> Any:
    """Start the MCP servers, run the agent with a hard time limit, and always stop the servers.
    ``hooks`` (``CancelHooks``) can stop the agent before any model or tool call. ``max_turns`` is the
    agent's turn limit (the Trader passes ``TRADER_MAX_TURNS``)."""
    async with AsyncExitStack() as stack:
        started: list[Any] = []
        for server in servers:
            name = str(getattr(server, "name", type(server).__name__))
            t0 = time.monotonic()
            try:
                started.append(await stack.enter_async_context(cast(Any, server)))
            except Exception as e:
                raise ToolServerError(f"tool server {name} did not start ({type(e).__name__})") from e
            log.info("tool server started", extra={"tool_server": name, "duration_ms": _ms(t0)})
        agent = agent_factory(started)
        return await asyncio.wait_for(
            Runner.run(agent, message, max_turns=max_turns, run_config=config, hooks=hooks), timeout_s
        )


def _ms(since: float) -> int:
    return round((time.monotonic() - since) * 1000)


def total_tokens(result: Any) -> int:
    try:
        return int(result.context_wrapper.usage.total_tokens)
    except Exception:  # noqa: BLE001
        return 0

"""Structured logs, run tracing, metrics and the agents' trace processors.

Every log line is one JSON object. Fields bound with ``log_context`` or ``span`` (run
ID, user reference, span IDs, request ID) are added to every line written inside that
block, including lines from deeper calls, so one CloudWatch Logs Insights query on
``run_id`` shows a whole run across the API, Planner, Researcher and Trader.

Tracing: a run's ``run_id`` is its trace ID. Each step is a span with its own
``span_id`` and the ``parent_span_id`` of the step that called it. The parent span ID
travels inside the payload when one Lambda invokes another (see ``invoke.py``). The
OpenAI Agents SDK traces of one run are grouped under the same run ID.

Logs carry run IDs, durations, token use and errors, and never secrets, tokens,
prompts or model output.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import sys
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Protocol

from agents import Span, Trace, TracingProcessor

from backend.shared.db import Repository

_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"(sk|pk)_(live|test)_[A-Za-z0-9]{10,}"),
    re.compile(r"tvly-[A-Za-z0-9\-]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{10,}"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}"),
]

MAX_FIELD_CHARS = 1000
MAX_TRACEBACK_CHARS = 4000

# Fields bound to the current request, run or step. Each block gets its own copy.
_context: ContextVar[dict[str, Any] | None] = ContextVar("pm_log_context", default=None)


class TraceSink(Protocol):
    """Saves a run's trace spans (``run_trace.RunTraceRecorder``); never raises."""

    def start(self, span_id: str, parent_id: str | None, kind: str, name: str, **attrs: Any) -> None: ...

    def end(self, span_id: str, error: bool = False, **attrs: Any) -> None: ...

    def record(
        self,
        span_id: str,
        parent_id: str | None,
        kind: str,
        name: str,
        started_at: str | None,
        ended_at: str | None,
        error: bool = False,
        **attrs: Any,
    ) -> None: ...


# The run whose trace the current block saves (set by the Planner, Researcher and Trader).
# Kept apart from the log context, because it holds the recorder, which never goes in a log line.
_trace_sink: ContextVar[TraceSink | None] = ContextVar("pm_trace_sink", default=None)

# Attributes every LogRecord has; anything else on a record came from ``extra``.
_RECORD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {"message", "asctime", "taskName"}


def redact(text: str) -> str:
    for p in _SECRET_PATTERNS:
        text = p.sub("[redacted]", text)
    return text


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        value = redact(value)
        return value if len(value) <= MAX_FIELD_CHARS else value[:MAX_FIELD_CHARS] + "..."
    return value


def new_span_id() -> str:
    return secrets.token_hex(8)


def current_context() -> dict[str, Any]:
    return dict(_context.get() or {})


def current_trace_sink() -> TraceSink | None:
    return _trace_sink.get()


@contextmanager
def trace_to(sink: TraceSink | None) -> Iterator[None]:
    """Save the trace spans of every step (and agent span) inside the block through ``sink``."""
    token = _trace_sink.set(sink)
    try:
        yield
    finally:
        _trace_sink.reset(token)


def current_span_id() -> str | None:
    value = (_context.get() or {}).get("span_id")
    return str(value) if value else None


@contextmanager
def log_context(**fields: Any) -> Iterator[dict[str, Any]]:
    """Add fields (None values are skipped) to every log line written inside the block."""
    merged = {**(_context.get() or {}), **{k: v for k, v in fields.items() if v is not None}}
    token = _context.set(merged)
    try:
        yield merged
    finally:
        _context.reset(token)


def _iso_ms(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "time": _iso_ms(record.created),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        payload.update({k: _clean(v) for k, v in (_context.get() or {}).items()})
        for key, value in record.__dict__.items():
            if key not in _RECORD_ATTRS and not key.startswith("_") and value is not None:
                payload[key] = _clean(value)
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, exc, tb = record.exc_info
            payload["error_type"] = payload.get("error_type") or exc_type.__name__
            payload.setdefault("error", _clean(str(exc)))
            text = "".join(traceback.format_exception(exc_type, exc, tb))
            payload["traceback"] = redact(text)[-MAX_TRACEBACK_CHARS:]
        return json.dumps(payload, default=str)


def setup_logging() -> logging.Logger:
    root = logging.getLogger()
    if not getattr(root, "_pm_configured", False):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(_JsonFormatter())
        root.handlers = [handler]
        root.setLevel(logging.INFO)
        for noisy in ("httpx", "botocore", "urllib3", "openai", "mcp", "werkzeug"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
        root._pm_configured = True  # type: ignore[attr-defined]
    return logging.getLogger("portfolio")


log = setup_logging()


def user_ref(user_id: str) -> str:
    """Short, stable reference for logs (full IDs stay in DynamoDB)."""
    import hashlib

    return hashlib.sha256(user_id.encode()).hexdigest()[:12]


def error_fields(e: BaseException) -> dict[str, str]:
    return {"error_type": type(e).__name__, "error": redact(str(e))[:MAX_FIELD_CHARS]}


@contextmanager
def span(name: str, **fields: Any) -> Iterator[dict[str, Any]]:
    """One traced step: logs "<name> started" and "<name> finished" (or "failed").

    The step gets a new ``span_id`` and the caller's span becomes its ``parent_span_id``,
    unless ``parent_span_id`` is passed (a step started by another Lambda). The yielded
    dict can be filled with result fields (tokens, status, ...) for the finish line.
    An exception is logged with its traceback and raised again.

    With ``trace_kind`` (run, lambda or step) the step is also saved as a span of the run's
    trace when a recorder is set (``trace_to``); ``trace_name`` is its label there, and
    ``trace_parent`` a parent for the trace only (the agent tool span that started it).
    """
    parent = fields.pop("parent_span_id", None) or current_span_id()
    trace_kind = fields.pop("trace_kind", None)
    trace_name = fields.pop("trace_name", None) or name
    trace_parent = fields.pop("trace_parent", None) or parent
    span_id = new_span_id()
    sink = _trace_sink.get() if trace_kind else None
    with log_context(**fields, span=name, span_id=span_id, parent_span_id=parent):
        result: dict[str, Any] = {}
        started = time.monotonic()
        log.info(f"{name} started")
        if sink is not None:
            sink.start(span_id, trace_parent, str(trace_kind), str(trace_name), model=fields.get("model"))
        try:
            yield result
        except BaseException as e:
            duration_ms = round((time.monotonic() - started) * 1000)
            if sink is not None:
                sink.end(span_id, error=True)
            extra = {"duration_ms": duration_ms, "outcome": "error", **result}
            if getattr(e, "_pm_logged", False):  # the traceback is already in an inner step's line
                log.error(f"{name} failed", extra={**extra, **error_fields(e)})
            else:
                log.error(f"{name} failed", exc_info=True, extra=extra)
                with suppress(AttributeError):
                    e._pm_logged = True  # type: ignore[attr-defined]
            raise
        duration_ms = round((time.monotonic() - started) * 1000)
        outcome = result.pop("outcome", "ok")
        if sink is not None:
            tokens = result.get("tokens")
            sink.end(span_id, error=outcome not in ("ok", "fallback"), tokens=tokens if tokens else None)
        level = logging.INFO if outcome == "ok" else logging.WARNING
        log.log(level, f"{name} finished", extra={"duration_ms": duration_ms, "outcome": outcome, **result})


def emit_metric(name: str, value: float = 1, unit: str = "Count", **dims: str) -> None:
    """CloudWatch Embedded Metric Format: a log line that becomes a metric."""
    print(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": "PortfolioManager",
                            "Dimensions": [list(dims)],
                            "Metrics": [{"Name": name, "Unit": unit}],
                        }
                    ],
                },
                name: value,
                **dims,
            }
        )
    )


def _span_meta(obj: Trace | Span) -> dict[str, Any]:
    meta = getattr(obj, "metadata", None)
    if meta is None:
        meta = getattr(obj, "trace_metadata", None)
    return meta or {}


def _span_duration_ms(span_obj: Span) -> int | None:
    try:
        start = datetime.fromisoformat(str(span_obj.started_at))
        end = datetime.fromisoformat(str(span_obj.ended_at))
        return round((end - start).total_seconds() * 1000)
    except Exception:  # noqa: BLE001
        return None


class StructuredLogTracer(TracingProcessor):
    """Writes one JSON log line for each finished agent, tool, MCP and model-call span.

    Only names, durations, token counts and errors are logged (never prompts, tool
    arguments or model output), so a slow or failing tool call can be found in
    CloudWatch without the OpenAI dashboard.
    """

    LOGGED = {"agent", "function", "mcp_tools", "generation", "response", "handoff", "guardrail"}

    def on_trace_start(self, trace: Trace) -> None:
        pass

    def on_trace_end(self, trace: Trace) -> None:
        pass

    def on_span_start(self, span: Span) -> None:
        pass

    def on_span_end(self, span: Span) -> None:
        try:
            data = span.span_data
            kind = str(getattr(data, "type", None) or "span")
            if kind not in self.LOGGED:
                return
            fields: dict[str, Any] = {"agent_span": kind, "duration_ms": _span_duration_ms(span)}
            for attr in ("name", "server", "model"):
                value = getattr(data, attr, None)
                if value:
                    fields[f"agent_{attr}"] = str(value)
            usage = getattr(data, "usage", None)
            if isinstance(usage, dict):
                tokens = usage.get("total_tokens") or (usage.get("input_tokens", 0) + usage.get("output_tokens", 0))
                if tokens:
                    fields["tokens"] = tokens
            response = getattr(data, "response", None)
            response_usage = getattr(response, "usage", None)
            if response_usage is not None and getattr(response_usage, "total_tokens", None):
                fields["tokens"] = response_usage.total_tokens
            run_id = _span_meta(span).get("run_id")
            if run_id and "run_id" not in current_context():
                fields["run_id"] = run_id
            if span.error:
                message = span.error.get("message", "") if isinstance(span.error, dict) else str(span.error)
                log.warning(f"agent {kind} error", extra={**fields, "outcome": "error", "error": message})
            else:
                log.info(f"agent {kind}", extra={**fields, "outcome": "ok"})
        except Exception:  # noqa: BLE001,S110 - logging must never break a run
            pass

    def force_flush(self) -> None:
        pass

    def shutdown(self) -> None:
        pass


class ActivityLogTracer(TracingProcessor):
    """Writes trace and span events to the user's activity log, like the reference LogTracer."""

    def __init__(self, repo: Repository):
        self.repo = repo

    @staticmethod
    def _meta(obj: Trace | Span) -> dict[str, Any]:
        return _span_meta(obj)

    def _write(
        self, obj: Trace | Span, kind: str, message: str, tool: str | None = None, phase: str | None = None
    ) -> None:
        meta = self._meta(obj)
        user_id = meta.get("user_id")
        if not user_id:
            return
        try:
            self.repo.write_log(
                user_id,
                kind,
                redact(message),
                run_id=meta.get("run_id"),
                agent=meta.get("agent"),
                tool=tool,
                phase=phase,
            )
        except Exception:  # noqa: BLE001,S110 - logging must never break a run
            pass

    def on_trace_start(self, trace: Trace) -> None:
        self._write(trace, "trace", f"Started: {trace.name}")

    def on_trace_end(self, trace: Trace) -> None:
        self._write(trace, "trace", f"Ended: {trace.name}")

    def _describe(self, span: Span, verb: str) -> tuple[str, str]:
        data = span.span_data
        kind = getattr(data, "type", None) or "span"
        message = verb
        if data is not None:
            message += f" {kind}"
            name = getattr(data, "name", None)
            if name:
                message += f" {name}"
            server = getattr(data, "server", None)
            if server:
                message += f" {server}"
        if span.error:
            message += f" error: {span.error.get('message', '')}" if isinstance(span.error, dict) else " error"
        return kind, message

    @staticmethod
    def _tool(span: Span) -> str | None:
        """The tool's name for a function (tool call) span; its arguments are never logged."""
        data = span.span_data
        if getattr(data, "type", None) == "function":
            name = getattr(data, "name", None)
            return str(name) if name else None
        return None

    def on_span_start(self, span: Span) -> None:
        kind, message = self._describe(span, "Started")
        self._write(span, kind, message, tool=self._tool(span), phase="start")

    def on_span_end(self, span: Span) -> None:
        kind, message = self._describe(span, "Ended")
        self._write(span, kind, message, tool=self._tool(span), phase="end")

    def force_flush(self) -> None:
        pass

    def shutdown(self) -> None:
        pass

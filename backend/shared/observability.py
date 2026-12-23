"""Logging, metrics and the activity-log tracer.

Logs carry run IDs, durations, token use and errors, and never secrets or tokens.
The tracer finds the user from trace metadata (the reference parsed the trace ID).
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from typing import Any

from agents import Span, Trace, TracingProcessor

from backend.shared.db import Repository

_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"(sk|pk)_(live|test)_[A-Za-z0-9]{10,}"),
    re.compile(r"tvly-[A-Za-z0-9\-]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{10,}"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}"),
]


def redact(text: str) -> str:
    for p in _SECRET_PATTERNS:
        text = p.sub("[redacted]", text)
    return text


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        for key in ("run_id", "user", "duration_s", "tokens", "status", "error"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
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


def user_ref(user_id: str) -> str:
    """Short, stable reference for logs (full IDs stay in DynamoDB)."""
    import hashlib

    return hashlib.sha256(user_id.encode()).hexdigest()[:12]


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


class ActivityLogTracer(TracingProcessor):
    """Writes trace and span events to the user's activity log, like the reference LogTracer."""

    def __init__(self, repo: Repository):
        self.repo = repo

    @staticmethod
    def _meta(obj: Trace | Span) -> dict[str, Any]:
        meta = getattr(obj, "metadata", None)
        if meta is None:
            meta = getattr(obj, "trace_metadata", None)
        return meta or {}

    def _write(self, obj: Trace | Span, kind: str, message: str) -> None:
        meta = self._meta(obj)
        user_id = meta.get("user_id")
        if not user_id:
            return
        try:
            self.repo.write_log(user_id, kind, redact(message), run_id=meta.get("run_id"))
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

    def on_span_start(self, span: Span) -> None:
        kind, message = self._describe(span, "Started")
        self._write(span, kind, message)

    def on_span_end(self, span: Span) -> None:
        kind, message = self._describe(span, "Ended")
        self._write(span, kind, message)

    def force_flush(self) -> None:
        pass

    def shutdown(self) -> None:
        pass

"""Run traces for the dashboard's Trace card.

A run's trace is a tree of spans saved in the traces table (one item per span, sort key
``<run_id>#<span_id>``): the run, each call to another agent Lambda, each agent step, each
agent, each Bedrock model call (model ID and tokens) and each tool call (tool name and, for
an MCP tool, its server). Only names, times, token counts and whether a span failed are
saved; never prompts, tool arguments or model output.

Three Lambdas write one run's trace. ``RunTraceRecorder`` saves the spans of one Lambda's
part: ``observability.span`` steps with a ``trace_kind`` (set with ``trace_to``), and the
OpenAI Agents SDK spans through ``RunTraceProcessor``. The parent IDs join the parts: an
agent call puts its span ID in the payload, and an SDK trace's top spans hang under the step
whose span ID is in the trace metadata (``common.run_config``).

``trace_view`` turns the saved spans into what ``GET /api/runs/{run_id}/trace`` returns.
A trace is never needed for a run to work, so saving one never raises.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from agents import Span, Trace, TracingProcessor

from backend.shared.config import MAX_TRACE_SPANS, MODELS_BY_ID
from backend.shared.db import Repository
from backend.shared.observability import current_trace_sink, log

# The kinds a span can have, from the outside in.
KINDS = ("run", "lambda", "step", "agent", "llm", "tool")
MAX_NAME_CHARS = 120
ACTIVE_STATUSES = ("queued", "running")


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _iso(value: Any) -> str | None:
    """The SDK's span times (ISO-8601, with an offset) as UTC text with a Z."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RunTraceRecorder:
    """Saves the trace spans of one Lambda's part of one run. Errors are logged, never raised."""

    def __init__(self, repo: Repository, user_id: str, run_id: str, limit: int = MAX_TRACE_SPANS):
        self.repo = repo
        self.user_id = user_id
        self.run_id = run_id
        self.limit = limit
        self.saved = 0
        self._open: set[str] = set()  # spans this recorder saved at their start, waiting for ``end``
        self._warned = False

    def _room(self) -> bool:
        if self.saved < self.limit:
            self.saved += 1
            return True
        if not self._warned:
            log.warning("trace span limit reached; later spans of this call are not saved", extra={"limit": self.limit})
            self._warned = True
        return False

    def start(self, span_id: str, parent_id: str | None, kind: str, name: str, **attrs: Any) -> None:
        """A span that has started; ``end`` adds its end time."""
        if not self._room():
            return
        if self._put(
            span_id, parent_id=parent_id, kind=kind, name=name[:MAX_NAME_CHARS], started_at=now_iso(), **attrs
        ):
            self._open.add(span_id)

    def end(self, span_id: str, error: bool = False, **attrs: Any) -> None:
        """Ends a span this recorder saved at its start; any other span (over the limit) is skipped."""
        if span_id not in self._open:
            return
        self._open.discard(span_id)
        try:
            self.repo.end_trace_span(self.user_id, self.run_id, span_id, ended_at=now_iso(), error=error, **attrs)
        except Exception:  # noqa: BLE001 - a trace must never break a run
            log.warning("could not save a trace span", exc_info=True)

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
    ) -> None:
        """A whole span at once (model and tool calls, saved when they end)."""
        if not self._room():
            return
        self._put(
            span_id,
            parent_id=parent_id,
            kind=kind,
            name=name[:MAX_NAME_CHARS],
            started_at=started_at or now_iso(),
            ended_at=ended_at or now_iso(),
            error=error,
            **attrs,
        )

    def _put(self, span_id: str, **fields: Any) -> bool:
        try:
            self.repo.put_trace_span(self.user_id, self.run_id, span_id, **fields)
            return True
        except Exception:  # noqa: BLE001 - a trace must never break a run
            log.warning("could not save a trace span", exc_info=True)
            return False


def _tokens(data: Any) -> int | None:
    usage = getattr(data, "usage", None)
    if isinstance(usage, dict):
        total = usage.get("total_tokens") or (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0)
        return int(total) or None
    response_usage = getattr(getattr(data, "response", None), "usage", None)
    total = getattr(response_usage, "total_tokens", None)
    return int(total) if total else None


class RunTraceProcessor(TracingProcessor):
    """Saves the Agents SDK's agent, model-call and tool-call spans into the run's trace.

    It writes through the recorder of the step that runs the agent (``observability.trace_to``),
    so spans from a run without a recorder (tests, the strategy guard) are skipped. Spans of
    other kinds (the SDK's task and turn spans, MCP tool listings) are not saved: their
    children hang under the nearest saved span above them.
    """

    SAVED = ("agent", "generation", "response", "function")

    def __init__(self) -> None:
        self._skipped: dict[str, str | None] = {}  # an open span that isn't saved -> its parent

    def on_trace_start(self, trace: Trace) -> None:
        pass

    def on_trace_end(self, trace: Trace) -> None:
        pass

    def _parent(self, span: Span[Any]) -> str | None:
        parent = str(span.parent_id) if span.parent_id else None
        for _ in range(50):  # skip past spans that aren't saved
            if parent is None or parent not in self._skipped:
                break
            parent = self._skipped[parent]
        if parent:
            return parent
        meta = span.trace_metadata or {}
        return str(meta["span_id"]) if meta.get("span_id") else None

    def on_span_start(self, span: Span[Any]) -> None:
        try:
            sink = current_trace_sink()
            data = span.span_data
            kind = getattr(data, "type", None)
            if sink is None:
                return
            if kind not in self.SAVED:
                self._skipped[str(span.span_id)] = str(span.parent_id) if span.parent_id else None
                return
            if kind != "agent":
                return  # model and tool calls are saved whole when they end
            sink.start(str(span.span_id), self._parent(span), "agent", str(getattr(data, "name", None) or "Agent"))
        except Exception:  # noqa: BLE001,S110 - tracing must never break a run
            pass

    def on_span_end(self, span: Span[Any]) -> None:
        try:
            sink = current_trace_sink()
            if sink is None:
                return
            data = span.span_data
            kind = getattr(data, "type", None)
            error = bool(span.error)
            if kind not in self.SAVED:
                self._skipped.pop(str(span.span_id), None)  # its children have all ended
            elif kind == "agent":
                sink.end(str(span.span_id), error=error)
            elif kind in ("generation", "response"):
                model = str(getattr(data, "model", None) or getattr(getattr(data, "response", None), "model", "") or "")
                sink.record(
                    str(span.span_id),
                    self._parent(span),
                    "llm",
                    model or "model call",
                    _iso(span.started_at),
                    _iso(span.ended_at),
                    error=error,
                    model=model or None,
                    tokens=_tokens(data),
                )
            elif kind == "function":
                mcp = getattr(data, "mcp_data", None)
                server = mcp.get("server") if isinstance(mcp, dict) else None
                sink.record(
                    str(span.span_id),
                    self._parent(span),
                    "tool",
                    str(getattr(data, "name", None) or "tool"),
                    _iso(span.started_at),
                    _iso(span.ended_at),
                    error=error,
                    server=str(server) if server else None,
                )
        except Exception:  # noqa: BLE001,S110 - tracing must never break a run
            pass

    def force_flush(self) -> None:
        pass

    def shutdown(self) -> None:
        pass


# ---------------------------------------------------------------- the API's view of a trace

_BEDROCK_LABELS = {m.bedrock_id: m.label for m in MODELS_BY_ID.values()}


def model_label(model: str | None) -> str | None:
    """The app's name for a Bedrock model ID (e.g. "gpt-oss-120b"), or the ID itself."""
    if not model:
        return None
    return _BEDROCK_LABELS.get(model) or (MODELS_BY_ID[model].label if model in MODELS_BY_ID else model)


def _epoch(value: Any) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(Decimal(str(value)))
    except Exception:  # noqa: BLE001
        return None


def _names(spans: list[dict[str, Any]], kind: str, key: str = "name") -> list[str]:
    return sorted({str(s[key]) for s in spans if s["kind"] == kind and s.get(key)})


def trace_view(run: dict[str, Any], items: list[dict[str, Any]], now: float | None = None) -> dict[str, Any]:
    """The run's spans as a list (parents before children, in start order) with offsets from the
    trace's start in milliseconds, plus the counts the Trace card shows. When the run is over, a
    span that never ended (its Lambda stopped) ends with the trace and counts as failed."""
    now = now if now is not None else datetime.now(UTC).timestamp()
    active = run.get("status") in ACTIVE_STATUSES
    spans: list[dict[str, Any]] = []
    for item in items:
        start = _epoch(item.get("started_at"))
        if start is None or item.get("kind") not in KINDS:
            continue
        model = str(item["model"]) if item.get("model") else None
        spans.append(
            {
                "id": str(item["span_id"]),
                "parent_id": str(item["parent_id"]) if item.get("parent_id") else None,
                "kind": str(item["kind"]),
                "name": model_label(model) if item.get("kind") == "llm" and model else str(item.get("name") or ""),
                "model": model,
                "server": str(item["server"]) if item.get("server") else None,
                "tokens": _int(item.get("tokens")),
                "error": bool(item.get("error")),
                "_start": start,
                "_end": _epoch(item.get("ended_at")),
            }
        )
    if not spans:
        return {
            "run_id": run.get("run_id"),
            "status": run.get("status"),
            "active": active,
            "spans": [],
            "summary": None,
        }

    trace_start = min(s["_start"] for s in spans)
    ends = [s["_end"] for s in spans if s["_end"] is not None]
    trace_end = now if active else max(ends or [trace_start])
    trace_end = max(trace_end, *ends) if ends else trace_end
    for s in spans:
        if s["_end"] is None and not active:
            s["_end"], s["error"] = trace_end, True  # its Lambda stopped before the span ended

    by_id = {s["id"]: s for s in spans}
    children: dict[str | None, list[dict[str, Any]]] = {}
    for s in spans:
        parent = s["parent_id"] if s["parent_id"] in by_id and s["parent_id"] != s["id"] else None
        children.setdefault(parent, []).append(s)
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()

    def walk(parent: str | None, depth: int) -> None:
        for s in sorted(children.get(parent, []), key=lambda x: (x["_start"], KINDS.index(x["kind"]))):
            if s["id"] in seen:
                continue
            seen.add(s["id"])
            out = {k: v for k, v in s.items() if not k.startswith("_")}
            out["parent_id"] = parent
            out["depth"] = depth
            out["start_ms"] = round((s["_start"] - trace_start) * 1000)
            out["duration_ms"] = round((s["_end"] - s["_start"]) * 1000) if s["_end"] is not None else None
            ordered.append(out)
            walk(s["id"], depth + 1)

    walk(None, 0)

    summary = {
        "duration_ms": round((trace_end - trace_start) * 1000),
        "agents": {"count": len(_names(spans, "agent")), "names": _names(spans, "agent")},
        "lambdas": {"count": sum(s["kind"] == "lambda" for s in spans), "names": _names(spans, "lambda")},
        "llm_calls": {"count": sum(s["kind"] == "llm" for s in spans), "names": _names(spans, "llm")},
        "tool_calls": {"count": sum(s["kind"] == "tool" for s in spans), "names": _names(spans, "tool")},
        "tokens": sum(s["tokens"] or 0 for s in spans if s["kind"] == "llm"),
        "errors": sum(s["error"] for s in spans),
    }
    return {
        "run_id": run.get("run_id"),
        "status": run.get("status"),
        "active": active,
        "spans": ordered,
        "summary": summary,
    }

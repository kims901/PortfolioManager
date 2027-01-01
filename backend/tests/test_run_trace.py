"""Run traces: the spans saved for the dashboard's Trace card, and the API's view of them."""

from __future__ import annotations

from typing import Any

from agents import Agent, Runner, function_tool, set_trace_processors
from agents.testing import ScriptedModel, assistant_message, function_call

from backend.agents.common import run_config
from backend.shared import invoke
from backend.shared.invoke import invoke_sync, register_local
from backend.shared.observability import span, trace_to
from backend.shared.run_trace import RunTraceProcessor, RunTraceRecorder, trace_view


def _spans(repo, run_id: str = "r-1") -> dict[str, dict[str, Any]]:
    return {str(s["name"]): s for s in repo.read_trace("user_alice", run_id)}


def test_traced_steps_and_agent_calls_are_saved_and_nest(repo, monkeypatch):
    def researcher(payload: dict[str, Any]) -> dict[str, Any]:
        with (
            trace_to(RunTraceRecorder(repo, "user_alice", "r-1")),
            span("research", parent_span_id=payload["parent_span_id"], trace_kind="step", trace_name="Research") as s,
        ):
            s["tokens"] = 42
        return {"ok": True}

    monkeypatch.setattr(invoke, "_local_handlers", {})
    register_local("pm-backend-researcher", researcher)
    with trace_to(RunTraceRecorder(repo, "user_alice", "r-1")), span("run", trace_kind="run", trace_name="Run"):
        invoke_sync("pm-backend-researcher", {"user_id": "user_alice"}, 10)
        with span("not in the trace"):
            pass

    spans = _spans(repo)
    assert set(spans) == {"Run", "Researcher Lambda", "Research"}  # steps without trace_kind stay in the logs only
    assert spans["Researcher Lambda"]["parent_id"] == spans["Run"]["span_id"]
    assert spans["Research"]["parent_id"] == spans["Researcher Lambda"]["span_id"]
    assert spans["Research"]["kind"] == "step" and int(spans["Research"]["tokens"]) == 42
    assert all(s["ended_at"] >= s["started_at"] and not s["error"] for s in spans.values())
    assert all(int(s["ttl"]) > 0 for s in spans.values())


def test_a_failed_step_is_saved_as_failed(repo):
    try:
        with trace_to(RunTraceRecorder(repo, "user_alice", "r-1")), span("run", trace_kind="run", trace_name="Run"):
            raise ValueError("boom")
    except ValueError:
        pass
    assert _spans(repo)["Run"]["error"] is True


def test_nothing_is_saved_without_a_recorder_and_a_full_recorder_stops(repo):
    with span("run", trace_kind="run", trace_name="Run"):
        pass
    assert repo.read_trace("user_alice", "r-1") == []
    recorder = RunTraceRecorder(repo, "user_alice", "r-1", limit=2)
    with trace_to(recorder):
        for i in range(4):
            with span(f"step {i}", trace_kind="step"):
                pass
    assert len(repo.read_trace("user_alice", "r-1")) == 2


async def test_agent_model_and_tool_calls_are_saved_under_the_step_by_name_only(repo):
    @function_tool
    def tavily_search(query: str) -> str:
        """Pretend search."""
        return "results"

    model = ScriptedModel(
        [[function_call("tavily_search", {"query": "secret question"}, call_id="s1")], [assistant_message("brief")]],
        emit_traces=True,
    )
    set_trace_processors([RunTraceProcessor()])
    try:
        with (
            trace_to(RunTraceRecorder(repo, "user_alice", "r-1")),
            span("research", trace_kind="step", trace_name="Research"),
        ):
            await Runner.run(
                Agent(name="Researcher", model=model, tools=[tavily_search]),
                "research",
                run_config=run_config("research-initial", "user_alice", "r-1"),
            )
    finally:
        set_trace_processors([])

    rows = repo.read_trace("user_alice", "r-1")
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_kind.setdefault(str(row["kind"]), []).append(row)
    (step,) = by_kind["step"]
    (agent,) = by_kind["agent"]
    (tool,) = by_kind["tool"]
    assert agent["name"] == "Researcher" and agent["parent_id"] == step["span_id"] and agent.get("ended_at")
    assert tool["name"] == "tavily_search" and tool["parent_id"] == agent["span_id"]
    assert len(by_kind["llm"]) == 2 and all(r["parent_id"] == agent["span_id"] for r in by_kind["llm"])
    assert not any("secret question" in str(v) for r in rows for v in r.values())  # never the arguments


def _item(
    span_id: str, parent: str | None, kind: str, name: str, start: str, end: str | None, **kw: Any
) -> dict[str, Any]:
    item = {"span_id": span_id, "parent_id": parent, "kind": kind, "name": name, "started_at": start, **kw}
    if end:
        item["ended_at"] = end
    return item


ITEMS = [
    _item("b", "a", "lambda", "Researcher Lambda", "2027-01-01T10:00:01.000Z", "2027-01-01T10:00:41.000Z"),
    _item("a", "api-span", "run", "Planner run", "2027-01-01T10:00:00.000Z", "2027-01-01T10:01:40.000Z"),
    _item("c", "b", "agent", "Researcher", "2027-01-01T10:00:02.000Z", "2027-01-01T10:00:40.000Z"),
    _item(
        "d",
        "c",
        "llm",
        "openai.gpt-oss-120b-1:0",
        "2027-01-01T10:00:03.000Z",
        "2027-01-01T10:00:05.500Z",
        model="openai.gpt-oss-120b-1:0",
        tokens=1200,
    ),
    _item("e", "c", "tool", "tavily_search", "2027-01-01T10:00:06.000Z", "2027-01-01T10:00:07.000Z", server="tavily"),
    _item("f", "a", "lambda", "Trader Lambda", "2027-01-01T10:00:42.000Z", None),
]


def test_the_view_orders_spans_as_a_tree_and_counts_them():
    view = trace_view({"run_id": "r-1", "status": "failed"}, ITEMS)
    spans = view["spans"]
    assert [s["id"] for s in spans] == ["a", "b", "c", "d", "e", "f"]
    assert [s["depth"] for s in spans] == [0, 1, 2, 3, 3, 1]
    assert spans[0]["parent_id"] is None  # its parent (the API's span) is not in the trace
    assert spans[1]["start_ms"] == 1000 and spans[1]["duration_ms"] == 40000
    assert spans[5]["error"] is True and spans[5]["duration_ms"] == 58000  # never ended, the run is over
    summary = view["summary"]
    assert summary["duration_ms"] == 100000 and summary["tokens"] == 1200 and summary["errors"] == 1
    assert summary["agents"] == {"count": 1, "names": ["Researcher"]}
    assert summary["lambdas"]["count"] == 2 and summary["tool_calls"]["names"] == ["tavily_search"]
    assert summary["llm_calls"]["count"] == 1 and spans[3]["server"] is None and spans[4]["server"] == "tavily"


def test_a_running_trace_keeps_open_spans_open():
    view = trace_view({"run_id": "r-1", "status": "running"}, ITEMS, now=1798797720.0)
    open_span = next(s for s in view["spans"] if s["id"] == "f")
    assert view["active"] is True and open_span["duration_ms"] is None and open_span["error"] is False


def test_a_run_without_spans_has_an_empty_trace():
    view = trace_view({"run_id": "r-1", "status": "skipped_market_closed"}, [])
    assert view["spans"] == [] and view["summary"] is None

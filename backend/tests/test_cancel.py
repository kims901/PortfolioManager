"""Cancelling a run, and the agent activity that the Run now window shows."""

from __future__ import annotations

import pytest
from agents import Agent, Runner, function_tool
from agents.testing import ScriptedModel, assistant_message, function_call

from backend.agents.cancel import CancelHooks, RunCancelled


async def test_an_agent_stops_before_its_next_tool_call_once_cancelled(repo):
    repo.put_run("user_alice", "r-1", status="running")
    calls: list[str] = []

    @function_tool
    def place_trade(symbol: str) -> str:
        """Pretend trade."""
        calls.append(symbol)
        repo.update_run("user_alice", "r-1", status="cancelled", cancel_requested=True)  # the user cancels now
        return "done"

    model = ScriptedModel(
        [
            [function_call("place_trade", {"symbol": "AAPL"}, call_id="t1")],
            [function_call("place_trade", {"symbol": "MSFT"}, call_id="t2")],
            [assistant_message("finished")],
        ]
    )
    agent = Agent(name="Trader", model=model, tools=[place_trade])
    with pytest.raises(RunCancelled):
        await Runner.run(agent, "trade", hooks=CancelHooks(repo, "user_alice", "r-1"))
    assert calls == ["AAPL"]  # the second trade never started


async def test_hooks_let_a_run_that_was_not_cancelled_finish(repo):
    repo.put_run("user_alice", "r-2", status="running")
    model = ScriptedModel([[assistant_message("finished")]])
    result = await Runner.run(Agent(name="Trader", model=model), "trade", hooks=CancelHooks(repo, "user_alice", "r-2"))
    assert result.final_output == "finished"


async def test_tool_calls_are_logged_with_their_agent_and_name_only(repo):
    from agents import set_trace_processors

    from backend.agents.common import run_config
    from backend.shared.observability import ActivityLogTracer

    @function_tool
    def tavily_search(query: str) -> str:
        """Pretend search."""
        return "results"

    model = ScriptedModel(
        [[function_call("tavily_search", {"query": "secret question"}, call_id="s1")], [assistant_message("brief")]]
    )
    set_trace_processors([ActivityLogTracer(repo)])
    try:
        await Runner.run(
            Agent(name="Researcher", model=model, tools=[tavily_search]),
            "research",
            run_config=run_config("research-initial", "user_alice", "r-9"),
        )
    finally:
        set_trace_processors([])
    rows = repo.read_run_logs("user_alice", "r-9", "2000-01-01")
    tool_rows = [r for r in rows if r.get("tool") == "tavily_search"]
    assert [r["phase"] for r in tool_rows] == ["start", "end"]
    assert all(r["agent"] == "researcher" for r in rows)
    assert not any("secret question" in r["message"] for r in rows)  # arguments are never logged

"""Cancelling a run stops an agent at its next model or tool call."""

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

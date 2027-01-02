"""Fixes from the Dec 26 code review: prompts match the follow-up research limit, and a research
brief survives a failed save of the memory file."""

from __future__ import annotations

import json
from unittest import mock

from agents.testing import ScriptedModel, assistant_message

from backend.agents import common, researcher, templates
from backend.shared.config import MAX_FOLLOWUP_RESEARCH
from backend.shared.limits import Locks
from backend.shared.memory_store import MemoryConflict, MemoryStore
from backend.shared.models import ResearchBrief, ResearchRequest

BRIEF = {"summary": "Noted AAPL.", "findings": [], "sources": [], "as_of": "2026-12-26T15:00:00Z"}


def test_trader_prompts_promise_only_the_follow_ups_the_code_allows():
    brief = ResearchBrief.model_validate(BRIEF)
    texts = [
        templates.research_tool_description(),
        templates.trade_message("Buy quality.", "facts", brief, False),
        templates.rebalance_message("Buy quality.", "facts", brief, False),
    ]
    assert MAX_FOLLOWUP_RESEARCH == 1  # if this changes, the wording below changes with it
    for text in texts:
        assert "at most once" in text
        assert "twice" not in text


async def test_research_keeps_its_brief_when_the_memory_file_cannot_be_saved(repo):
    model = ScriptedModel([[assistant_message(json.dumps(BRIEF))]])
    common.set_model_override(lambda _role, _name: model)
    try:
        req = ResearchRequest(user_id="user_mem", run_id="r-1", request="Look at AAPL", model="amazon.nova-2-lite")
        with mock.patch.object(MemoryStore, "_upload", side_effect=MemoryConflict("memory changed")):
            resp = await researcher.research(req, repo, MemoryStore(repo), server_factory=lambda _path: [])
    finally:
        common.set_model_override(None)
    assert resp.ok, resp.error
    assert resp.brief is not None and resp.brief.summary == "Noted AAPL."
    assert Locks(repo).holder("user_mem", "memory") is None  # the memory lock is still released


async def test_research_still_fails_when_the_agent_fails(repo):
    model = ScriptedModel([[assistant_message("not json")]] * 3)
    common.set_model_override(lambda _role, _name: model)
    try:
        req = ResearchRequest(user_id="user_mem", run_id="r-2", request="Look at AAPL", model="amazon.nova-2-lite")
        resp = await researcher.research(req, repo, MemoryStore(repo), server_factory=lambda _path: [])
    finally:
        common.set_model_override(None)
    assert resp.ok is False and resp.brief is None


def test_the_trader_is_told_when_the_market_is_closed():
    brief = ResearchBrief.model_validate(BRIEF)
    for message in (templates.trade_message, templates.rebalance_message):
        assert templates.MARKET_CLOSED_NOTE in message("Buy quality.", "facts", brief, True, True)
        assert templates.MARKET_CLOSED_NOTE not in message("Buy quality.", "facts", brief, True, False)
        assert templates.MARKET_CLOSED_NOTE not in message("Buy quality.", "facts", brief, True)

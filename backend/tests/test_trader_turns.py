"""The Trader's turn limit: a run that reaches it after trading counts as done, and trades are always counted."""

from __future__ import annotations

import asyncio
import time
from decimal import Decimal
from typing import Any

import pytest
from agents.testing import ScriptedModel, assistant_message, function_call

from backend.agents import common, trader
from backend.shared.db import Repository
from backend.shared.models import ResearchBrief, TraderRequest

BRIEF = ResearchBrief(summary="Calm markets.", findings=[], sources=[], as_of="2027-01-01T00:00:00Z")


def _request(user_id: str, run_id: str) -> TraderRequest:
    return TraderRequest(
        user_id=user_id,
        run_id=run_id,
        mode="trade",
        model="openai.gpt-oss-120b",
        researcher_model="openai.gpt-oss-120b",
        brief=BRIEF,
        deadline_epoch=time.time() + 500,
    )


def _no_research(_fn: str, _payload: dict[str, Any], _timeout: int) -> dict[str, Any]:
    return {"ok": False, "error": "not in this test", "error_type": "unexpected"}


def _run(repo: Repository, req: TraderRequest, model: ScriptedModel) -> Any:
    common.set_model_override(lambda _role, _name: model)
    try:
        return asyncio.run(trader.run_trader(req, repo, server_factory=lambda _u, _r: [], invoke=_no_research))
    finally:
        common.set_model_override(None)


@pytest.fixture
def few_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trader, "TRADER_MAX_TURNS", 3)


def _asks_forever() -> ScriptedModel:
    return ScriptedModel([[function_call("Researcher", {"request": "more?"}, call_id=f"c{i}")] for i in range(5)])


def test_reaching_the_turn_limit_after_a_trade_counts_as_done(
    repo: Repository, onboarded: str, prices: Any, few_turns: None
) -> None:
    repo.execute_trade(onboarded, "r-1", "buy", "AAPL", 2, Decimal("100"), "Fits the strategy.")

    resp = _run(repo, _request(onboarded, "r-1"), _asks_forever())

    assert resp.ok is True
    assert resp.trades == 1
    assert "limit of 3 steps" in resp.appraisal


def test_reaching_the_turn_limit_before_any_trade_fails_with_max_turns(
    repo: Repository, onboarded: str, prices: Any, few_turns: None
) -> None:
    resp = _run(repo, _request(onboarded, "r-2"), _asks_forever())

    assert resp.ok is False
    assert resp.error_type == "max_turns"
    assert resp.trades == 0


def test_a_normal_run_finishes_within_the_limit_and_counts_its_trades(
    repo: Repository, onboarded: str, prices: Any
) -> None:
    repo.execute_trade(onboarded, "r-3", "buy", "MSFT", 1, Decimal("200"), "Fits the strategy.")
    model = ScriptedModel([[assistant_message("Bought one MSFT. Outlook steady.")]])

    resp = _run(repo, _request(onboarded, "r-3"), model)

    assert resp.ok is True and resp.trades == 1
    assert resp.appraisal == "Bought one MSFT. Outlook steady."


def test_the_trader_gets_more_turns_than_the_researcher() -> None:
    from backend.shared.config import MAX_TURNS, TRADER_MAX_TURNS

    assert TRADER_MAX_TURNS > MAX_TURNS

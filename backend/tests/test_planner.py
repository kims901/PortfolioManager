"""Planner behaviour: alternation, locks, limits, market hours and failed research."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from agents.testing import ScriptedModel, assistant_message

from backend.agents import common
from backend.agents import planner as planner_module
from backend.agents.planner import PlannerDeps, run_planner
from backend.shared.config import get_settings
from backend.shared.limits import Locks
from backend.shared.models import PlannerEvent

BRIEF = {"summary": "Calm markets.", "findings": [], "sources": [], "as_of": "2026-12-23T00:00:00Z"}
FOCUS = {"focus": "Tech news", "symbols": ["AAPL"], "reason": "fits"}


@pytest.fixture
def planner_model():
    model = ScriptedModel([[assistant_message(json.dumps(FOCUS))]] * 5)
    common.set_model_override(lambda role, _name: model)
    yield model
    common.set_model_override(None)


class FakeLambdas:
    def __init__(self, research_ok: bool = True, trader_ok: bool = True):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.research_ok = research_ok
        self.trader_ok = trader_ok

    def __call__(self, function: str, payload: dict[str, Any], _timeout: int) -> dict[str, Any]:
        self.calls.append((function, payload))
        if function == get_settings().researcher_function:
            if not self.research_ok:
                return {"ok": False, "error": "search down"}
            return {"ok": True, "brief": BRIEF, "tokens": 10}
        if not self.trader_ok:
            return {"ok": False, "error": "model error"}
        return {"ok": True, "appraisal": "Held steady.", "trades": 0, "tokens": 20}

    def functions(self) -> list[str]:
        return [c[0] for c in self.calls]


def _deps(repo, fake, market_open=True) -> PlannerDeps:
    return PlannerDeps(repo=repo, settings=get_settings(), invoke=fake, market_open=lambda _sim: market_open)


def test_runs_alternate_trade_and_rebalance(repo, prices, onboarded, planner_model):
    fake = FakeLambdas()
    modes = []
    for _ in range(3):
        out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, fake))
        assert out["status"] == "succeeded"
        modes.append(repo.get_run(onboarded, out["run_id"])["mode"])
    assert modes == ["trade", "rebalance", "trade"]
    trader_payloads = [p for f, p in fake.calls if f == get_settings().trader_function]
    assert [p["mode"] for p in trader_payloads] == modes
    assert all(p["user_id"] == onboarded for _, p in fake.calls)


def test_mode_only_switches_after_success(repo, prices, onboarded, planner_model):
    run_planner(PlannerEvent(user_id=onboarded), _deps(repo, FakeLambdas(trader_ok=False)))
    assert repo.get_account(onboarded)["next_mode"] == "trade"
    run_planner(PlannerEvent(user_id=onboarded), _deps(repo, FakeLambdas()))
    assert repo.get_account(onboarded)["next_mode"] == "rebalance"


def test_run_now_can_pick_the_mode_for_one_run(repo, prices, onboarded, planner_model):
    # next_mode is trade; the user picks rebalance for this run.
    out = run_planner(PlannerEvent(user_id=onboarded, trigger="run_now", mode="rebalance"), _deps(repo, FakeLambdas()))
    assert out["status"] == "succeeded"
    assert repo.get_run(onboarded, out["run_id"])["mode"] == "rebalance"
    # The flip goes from the mode that ran, and the pick is not saved as a default.
    assert repo.get_account(onboarded)["next_mode"] == "trade"
    out = run_planner(PlannerEvent(user_id=onboarded, trigger="run_now"), _deps(repo, FakeLambdas()))
    assert repo.get_run(onboarded, out["run_id"])["mode"] == "trade"
    assert repo.get_account(onboarded)["next_mode"] == "rebalance"


def test_scheduled_runs_ignore_a_mode_in_the_event(repo, prices, onboarded, planner_model):
    out = run_planner(PlannerEvent(user_id=onboarded, trigger="schedule", mode="rebalance"), _deps(repo, FakeLambdas()))
    assert repo.get_run(onboarded, out["run_id"])["mode"] == "trade"


def test_handler_passes_the_mode_through(monkeypatch):
    seen = {}
    monkeypatch.setattr(planner_module, "Repository", lambda: object())
    monkeypatch.setattr(planner_module, "setup_tracing", lambda _repo: None)
    monkeypatch.setattr(planner_module, "run_planner", lambda event, _deps: seen.setdefault("event", event))
    planner_module.handler({"user_id": "u1", "trigger": "run_now", "run_id": "r-1", "mode": "rebalance"})
    assert seen["event"].mode == "rebalance"


def test_failed_first_research_means_no_trading(repo, prices, onboarded, planner_model):
    fake = FakeLambdas(research_ok=False)
    out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, fake))
    assert out["status"] == "research_failed"
    assert fake.functions() == [get_settings().researcher_function]  # the trader was never invoked
    run = repo.get_run(onboarded, out["run_id"])
    assert run["status"] == "research_failed" and "search down" in run["error"]
    assert repo.list_trades(onboarded) == []
    assert repo.get_account(onboarded)["next_mode"] == "trade"
    assert Locks(repo).holder(onboarded, "run") is None  # the lock is released


def test_market_closed_exits_before_any_llm_call(repo, prices, onboarded):
    model = ScriptedModel([])
    common.set_model_override(lambda role, _name: model)
    try:
        fake = FakeLambdas()
        out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, fake, market_open=False))
    finally:
        common.set_model_override(None)
    assert out["status"] == "skipped_market_closed"
    assert model.calls == () and fake.calls == []


def test_run_now_goes_ahead_when_the_market_is_closed(repo, prices, onboarded, planner_model):
    fake = FakeLambdas()
    out = run_planner(PlannerEvent(user_id=onboarded, trigger="run_now"), _deps(repo, fake, market_open=False))
    assert out["status"] == "succeeded"
    assert fake.functions() == [get_settings().researcher_function, get_settings().trader_function]


def test_run_now_skips_a_closed_market_when_its_setting_is_off(repo, prices, onboarded, planner_model):
    deps = _deps(repo, FakeLambdas(), market_open=False)
    deps.settings = replace(deps.settings, run_now_when_market_is_closed=False)
    out = run_planner(PlannerEvent(user_id=onboarded, trigger="run_now"), deps)
    assert out["status"] == "skipped_market_closed"


def test_scheduled_runs_still_skip_a_closed_market_unless_the_setting_is_on(repo, prices, onboarded, planner_model):
    deps = _deps(repo, FakeLambdas(), market_open=False)
    assert run_planner(PlannerEvent(user_id=onboarded, trigger="schedule"), deps)["status"] == "skipped_market_closed"
    deps.settings = replace(deps.settings, run_even_when_market_is_closed=True)
    assert run_planner(PlannerEvent(user_id=onboarded, trigger="schedule"), deps)["status"] == "succeeded"


def test_overlapping_runs_are_skipped(repo, prices, onboarded, planner_model):
    Locks(repo).acquire(onboarded, "run", "r-other", 600)
    fake = FakeLambdas()
    out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, fake))
    assert out["status"] == "skipped_locked" and fake.calls == []


def test_daily_cap_on_agent_runs(repo, prices, onboarded, planner_model):
    cap = get_settings().daily_run_cap
    statuses = [
        run_planner(PlannerEvent(user_id=onboarded), _deps(repo, FakeLambdas()))["status"] for _ in range(cap + 1)
    ]
    assert statuses[:cap] == ["succeeded"] * cap
    assert statuses[cap] == "skipped_limit"


def test_not_onboarded_user_is_skipped(repo, prices, planner_model):
    repo.ensure_account("user_new")
    out = run_planner(PlannerEvent(user_id="user_new"), _deps(repo, FakeLambdas()))
    assert out["status"] == "skipped_not_ready"


def test_each_agent_call_carries_the_run_and_the_calling_step(repo, prices, onboarded, planner_model):
    fake = FakeLambdas()
    out = run_planner(PlannerEvent(user_id=onboarded, parent_span_id="api-span"), _deps(repo, fake))
    research, trade = (p for _, p in fake.calls)
    assert research["run_id"] == trade["run_id"] == out["run_id"]
    assert research["parent_span_id"] and research["parent_span_id"] == trade["parent_span_id"]


def test_a_failed_agent_call_is_recorded_with_its_step_and_kind(repo, prices, onboarded, planner_model):
    from backend.shared.invoke import AgentInvokeError

    class TraderTimesOut(FakeLambdas):
        def __call__(self, function: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            if function == get_settings().trader_function:
                raise AgentInvokeError(function, "timeout", "no answer before the read timeout")
            return super().__call__(function, payload, timeout)

    out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, TraderTimesOut()))
    run = repo.get_run(onboarded, out["run_id"])
    assert out["status"] == run["status"] == "failed"
    assert run["error"].startswith("trade step: AgentInvokeError") and run["error_type"] == "timeout"
    assert Locks(repo).holder(onboarded, "run") is None


def test_failed_research_keeps_its_error_kind(repo, prices, onboarded, planner_model):
    class ResearchTimesOut(FakeLambdas):
        def __call__(self, function: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            self.calls.append((function, payload))
            return {"ok": False, "error": "research timed out after 170 s", "error_type": "timeout"}

    out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, ResearchTimesOut()))
    assert repo.get_run(onboarded, out["run_id"])["error_type"] == "timeout"


def test_the_run_records_which_agent_is_working(repo, prices, onboarded, planner_model):
    seen: list[str] = []

    class Watching(FakeLambdas):
        def __call__(self, function: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            seen.append(repo.get_run(onboarded, payload["run_id"])["agent"])
            return super().__call__(function, payload, timeout)

    out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, Watching()))
    assert seen == ["researcher", "trader"]
    assert repo.get_run(onboarded, out["run_id"])["agent"] == "trader"


def test_a_failed_run_keeps_the_agent_that_failed(repo, prices, onboarded, planner_model):
    out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, FakeLambdas(research_ok=False)))
    assert repo.get_run(onboarded, out["run_id"])["agent"] == "researcher"
    out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, FakeLambdas(trader_ok=False)))
    assert repo.get_run(onboarded, out["run_id"])["agent"] == "trader"
    assert any(row["message"].startswith("Trader failed") for row in repo.read_logs(onboarded, 20))


def test_a_skipped_run_says_why_in_the_activity_log(repo, prices, onboarded):
    run_planner(PlannerEvent(user_id=onboarded), _deps(repo, FakeLambdas(), market_open=False))
    assert any(row["message"] == "Run skipped: the market is closed" for row in repo.read_logs(onboarded, 20))


def _cancel(repo, user_id: str, run_id: str) -> None:
    repo.update_run(user_id, run_id, status="cancelled", cancel_requested=True)


def test_a_run_cancelled_during_research_never_trades(repo, prices, onboarded, planner_model):
    class CancelDuringResearch(FakeLambdas):
        def __call__(self, function: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            if function == get_settings().researcher_function:
                _cancel(repo, onboarded, payload["run_id"])
            return super().__call__(function, payload, timeout)

    fake = CancelDuringResearch()
    out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, fake))
    assert out["status"] == "cancelled"
    assert fake.functions() == [get_settings().researcher_function]  # the trader was never invoked
    run = repo.get_run(onboarded, out["run_id"])
    assert run["status"] == "cancelled" and run["agent"] == "researcher"
    assert repo.get_account(onboarded)["next_mode"] == "trade"
    assert Locks(repo).holder(onboarded, "run") is None


def test_a_run_cancelled_while_queued_does_not_start(repo, prices, onboarded, planner_model):
    repo.put_run(onboarded, "r-queued", status="queued", trigger="run_now")
    _cancel(repo, onboarded, "r-queued")
    fake = FakeLambdas()
    out = run_planner(PlannerEvent(user_id=onboarded, run_id="r-queued", trigger="run_now"), _deps(repo, fake))
    assert out["status"] == "cancelled" and fake.calls == []


def test_a_run_cancelled_during_trading_keeps_its_status(repo, prices, onboarded, planner_model):
    class CancelDuringTrade(FakeLambdas):
        def __call__(self, function: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            if function == get_settings().trader_function:
                _cancel(repo, onboarded, payload["run_id"])
                return {"ok": False, "error": "the run was cancelled", "error_type": "cancelled"}
            return super().__call__(function, payload, timeout)

    out = run_planner(PlannerEvent(user_id=onboarded), _deps(repo, CancelDuringTrade()))
    run = repo.get_run(onboarded, out["run_id"])
    assert out["status"] == run["status"] == "cancelled" and run["agent"] == "trader"


def test_scheduled_run_for_a_standard_user_is_skipped_and_the_schedule_paused(repo, prices, onboarded):
    fake = FakeLambdas()
    deleted: list[str] = []
    repo.update_settings(onboarded, schedule={"enabled": True, "kind": "interval", "minutes": 60})
    deps = _deps(repo, fake)
    deps.premium = lambda _user: False
    deps.delete_schedule = deleted.append
    out = run_planner(PlannerEvent(user_id=onboarded, trigger="schedule"), deps)
    assert out["status"] == "skipped_not_premium"
    assert fake.calls == []  # no model or agent call
    assert deleted == [onboarded]
    assert repo.get_account(onboarded)["schedule"]["enabled"] is False
    assert repo.get_run(onboarded, out["run_id"])["error"] == "Only Premium clients can set the schedule."


def test_scheduled_run_goes_ahead_when_clerk_cannot_say(repo, prices, onboarded, planner_model):
    fake = FakeLambdas()
    deps = _deps(repo, fake)
    deps.premium = lambda _user: None  # Clerk unreachable: never remove a schedule because of an outage
    deps.delete_schedule = lambda _user: pytest.fail("the schedule must stay")
    out = run_planner(PlannerEvent(user_id=onboarded, trigger="schedule"), deps)
    assert out["status"] == "succeeded"


def test_run_now_for_a_standard_user_still_runs(repo, prices, onboarded, planner_model):
    deps = _deps(repo, FakeLambdas())
    deps.premium = lambda _user: False
    assert run_planner(PlannerEvent(user_id=onboarded, trigger="run_now"), deps)["status"] == "succeeded"


def test_the_planner_uses_the_users_planner_model(repo, prices, onboarded, planner_model, monkeypatch):
    asked: list[tuple[str, str]] = []

    def override(role: str, name: str) -> Any:
        asked.append((role, name))
        return planner_model

    common.set_model_override(override)
    monkeypatch.setenv("USE_MANY_MODELS", "true")
    get_settings.cache_clear()
    try:
        # Run now uses the Settings choice; a scheduled run uses the schedule's (here none, so the default).
        repo.update_settings(onboarded, planner_model="deepseek.v3.2")
        out = run_planner(PlannerEvent(user_id=onboarded, trigger="run_now"), _deps(repo, FakeLambdas()))
        assert out["status"] == "succeeded"
        assert asked == [("planner", "deepseek.v3.2")]
        assert repo.get_run(onboarded, out["run_id"])["planner_model"] == "deepseek.v3.2"
        out = run_planner(PlannerEvent(user_id=onboarded, trigger="schedule"), _deps(repo, FakeLambdas()))
        assert out["status"] == "succeeded"
        assert asked[-1] == ("planner", "openai.gpt-oss-120b")
    finally:
        monkeypatch.delenv("USE_MANY_MODELS")
        get_settings.cache_clear()

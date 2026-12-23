"""Two full mocked Planner cycles for one user: one trade run, then one rebalance run."""

from backend.agents.local_cycle import run_cycles


def test_two_local_runs_trade_then_rebalance():
    summary = run_cycles()[0]
    assert [r["status"] for r in summary["runs"]] == ["succeeded", "succeeded"]
    assert [r["mode"] for r in summary["runs"]] == ["trade", "rebalance"]
    assert summary["holdings"] == {"AAPL": 3}
    assert len(summary["strategy_versions"]) == 2
    assert summary["memory_saved_bytes"] > 0
    assert summary["next_mode"] == "trade"

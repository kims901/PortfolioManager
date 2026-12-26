"""Local mode: run full Planner cycles for one user with every outside service mocked.

    uv run python -m backend.agents.local_cycle            # two runs: trade, then rebalance

What is real: the Planner, Researcher and Trader code, the Accounts, Push and
Market Data MCP servers (started as subprocesses, exactly as in Lambda), the
DynamoDB transactions, the memory download/upload flow and the activity tracer.

What is mocked: DynamoDB and S3 (a local moto server), the LLMs (scripted
responses), web search and the knowledge-graph server, and market prices
(the built-in simulator). No keys and no network access are needed.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import sys
from pathlib import Path
from typing import Any


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _prepare_env(port: int) -> None:
    for key in ("OPENAI_API_KEY", "TAVILY_API_KEY", "MASSIVE_API_KEY", "PUSHOVER_TOKEN", "SECRET_NAMES"):
        os.environ.pop(key, None)
    os.environ.update(
        {
            "AWS_ENDPOINT_URL": f"http://127.0.0.1:{port}",
            "AWS_ACCESS_KEY_ID": "local",
            "AWS_SECRET_ACCESS_KEY": "local",
            "AWS_SESSION_TOKEN": "local",
            "AWS_REGION": "us-east-1",
            "AWS_DEFAULT_REGION": "us-east-1",
            "LOCAL_MODE": "true",
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
            "RESEARCHER_FUNCTION": "local-researcher",
            "TRADER_FUNCTION": "local-trader",
        }
    )


def scripted_models() -> dict[str, Any]:
    from agents.testing import ScriptedModel, assistant_message, function_call

    focus = {"focus": "Large-cap tech with strong cash flow.", "symbols": ["AAPL", "MSFT"], "reason": "Fits value."}
    brief = {
        "summary": "Mocked research: Apple reported steady services growth; markets were calm.",
        "findings": [{"claim": "Apple services revenue grew year over year.", "symbols": ["AAPL"], "source_index": 0}],
        "sources": [{"title": "Mock source", "url": "https://example.com/apple", "date": "2026-12-22"}],
        "as_of": "2026-12-23T00:00:00Z",
    }
    planner = ScriptedModel([[assistant_message(json.dumps(focus))]] * 2)
    researcher = ScriptedModel([[assistant_message(json.dumps(brief))]] * 3)
    trader = ScriptedModel(
        [
            # Run 1: trade
            [function_call("lookup_share_price", {"symbol": "AAPL"}, call_id="c1")],
            [
                function_call(
                    "buy_shares",
                    {"symbol": "AAPL", "quantity": 5, "rationale": "Steady growth at a fair price."},
                    call_id="c2",
                )
            ],
            [function_call("push", {"message": "Bought 5 AAPL."}, call_id="c3")],
            [assistant_message("Bought 5 AAPL as a first value position. Cash remains high. Outlook steady.")],
            # Run 2: rebalance, with one follow-up research question and a strategy change
            [function_call("Researcher", {"request": "Any news on AAPL this week?"}, call_id="c4")],
            [
                function_call(
                    "sell_shares",
                    {"symbol": "AAPL", "quantity": 2, "rationale": "Trim to manage concentration."},
                    call_id="c5",
                )
            ],
            [
                function_call(
                    "change_strategy",
                    {
                        "strategy": "Value investing with position limits of 20%.",
                        "reason": "One holding was too large.",
                    },
                    call_id="c6",
                )
            ],
            [assistant_message("Trimmed AAPL to reduce concentration and added a position limit to the strategy.")],
        ]
    )
    return {"planner": planner, "researcher": researcher, "trader": trader}


def mock_researcher_servers(memory_db: Path) -> list[Any]:
    """Stands in for Fetch, Tavily and Memory: writes a note into the memory file like the real server would."""
    conn = sqlite3.connect(memory_db)
    conn.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, text TEXT)")
    conn.execute("INSERT INTO notes (text) VALUES ('AAPL: services growth noted')")
    conn.commit()
    conn.close()
    return []


def run_cycles(runs: int = 2, user_id: str = "user_local_demo") -> list[dict[str, Any]]:
    from moto.server import ThreadedMotoServer

    saved_env = dict(os.environ)
    port = _free_port()
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=port, verbose=False)
    server.start()
    try:
        _prepare_env(port)
        import asyncio

        import boto3

        from backend.agents import common, researcher, trader
        from backend.agents.planner import PlannerDeps, run_planner
        from backend.shared import invoke, secrets
        from backend.shared.config import get_settings
        from backend.shared.db import Repository
        from backend.shared.local_infra import create_bucket, create_tables
        from backend.shared.memory_store import MemoryStore, memory_key
        from backend.shared.models import PlannerEvent, ResearchRequest, TraderRequest
        from backend.shared.strategy_guard import GuardVerdict
        from backend.shared.styles import STYLES

        get_settings.cache_clear()
        secrets.reset_cache()
        settings = get_settings()
        create_tables(settings, boto3.client("dynamodb"))
        create_bucket(settings, boto3.client("s3"))
        repo = Repository(settings)

        models = scripted_models()
        common.set_model_override(lambda role, _name: models[role])
        common.setup_tracing(repo)

        def researcher_handler(event: dict[str, Any]) -> dict[str, Any]:
            req = ResearchRequest.model_validate(event)
            resp = asyncio.run(
                researcher.research(req, repo, MemoryStore(repo), server_factory=mock_researcher_servers)
            )
            return resp.model_dump(mode="json")

        def trader_handler(event: dict[str, Any]) -> dict[str, Any]:
            req = TraderRequest.model_validate(event)
            # The follow-up research runs in a worker thread, so it needs its own event loop.
            # The scripted strategy change passes a stand-in guardrail (the real one calls Bedrock).
            resp = asyncio.run(
                trader.run_trader(
                    req,
                    repo,
                    invoke=lambda fn, payload, _t: researcher_handler(payload),
                    guard=lambda _text: GuardVerdict(category="ok"),
                )
            )
            return resp.model_dump(mode="json")

        invoke.register_local(settings.researcher_function, researcher_handler)
        invoke.register_local(settings.trader_function, trader_handler)

        repo.ensure_account(user_id)
        repo.onboard(user_id, "patience", STYLES["patience"]["strategy"])

        results = []
        for _ in range(runs):
            out = run_planner(PlannerEvent(user_id=user_id, trigger="local"), PlannerDeps(repo=repo, settings=settings))
            run = repo.get_run(user_id, out["run_id"]) or {}
            results.append(
                {
                    "status": out["status"],
                    "mode": run.get("mode"),
                    "appraisal": run.get("appraisal"),
                    "trades": run.get("trades"),
                    "followups": run.get("followups"),
                    "error": run.get("error"),
                }
            )

        account = repo.get_account(user_id)
        memory_saved = boto3.client("s3").head_object(Bucket=settings.memory_bucket, Key=memory_key(user_id))
        summary = {
            "runs": results,
            "next_mode": account["next_mode"],
            "cash": str(account["balance"]),
            "holdings": {k: int(v["quantity"]) for k, v in account["holdings"].items()},
            "trades": [
                f"{t['side']} {t['quantity']} {t['symbol']}: {t['rationale']}" for t in repo.list_trades(user_id)
            ],
            "strategy_versions": [
                {"version": int(s["version"]), "reason": s["reason"]} for s in repo.strategy_history(user_id)
            ],
            "memory_saved_bytes": int(memory_saved["ContentLength"]),
            "activity_log_lines": len(repo.read_logs(user_id, 200)),
        }
        for model in models.values():
            model.assert_complete()
        return [summary]
    finally:
        from agents import set_trace_processors

        from backend.agents import common as _common
        from backend.shared import invoke as _invoke
        from backend.shared import secrets as _secrets
        from backend.shared.config import get_settings as _gs

        _common.set_model_override(None)
        _common._tracing_ready = False
        set_trace_processors([])
        _invoke._local_handlers.clear()
        os.environ.clear()
        os.environ.update(saved_env)
        _gs.cache_clear()
        _secrets.reset_cache()
        server.stop()


def main() -> int:
    summary = run_cycles()[0]
    print(json.dumps(summary, indent=2, default=str))
    ok = [r["status"] for r in summary["runs"]] == ["succeeded", "succeeded"]
    print("\nLocal cycle:", "PASSED" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

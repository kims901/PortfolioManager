"""Run the whole backend on your computer, for development from Cursor or VS Code.

    uv run python -m backend.local_server        # API on http://127.0.0.1:8000
    cd frontend && npm run dev                   # site on http://localhost:5173

DynamoDB, S3 and EventBridge Scheduler are replaced by an in-memory moto server, so
nothing touches AWS and data is lost when you stop the server. "Run now" runs the
Planner, Researcher and Trader in this process with the real MCP servers, the keys in
your .env (Tavily at least) and Amazon Bedrock for the models, signed with your AWS
profile (BEDROCK_AWS_PROFILE, "default" if unset). Bedrock is the only real AWS service
used. Schedules can be saved, but they do
not fire locally: use "Run now".

Sign-in uses your Clerk development instance: set CLERK_PUBLISHABLE_KEY in .env.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from backend.shared.config import load_dotenv_if_local

MOTO_PORT = int(os.getenv("LOCAL_MOTO_PORT", "5005"))


def _prepare() -> None:
    load_dotenv_if_local()
    from backend.shared.auth import issuer_from_publishable_key

    pk = os.getenv("CLERK_PUBLISHABLE_KEY") or os.getenv("VITE_CLERK_PUBLISHABLE_KEY", "")
    os.environ.update(
        {
            "LOCAL_MODE": "true",
            "AWS_ENDPOINT_URL": f"http://127.0.0.1:{MOTO_PORT}",
            "AWS_ACCESS_KEY_ID": "local",
            "AWS_SECRET_ACCESS_KEY": "local",
            "AWS_SESSION_TOKEN": "local",
            "AWS_REGION": "us-east-1",
            "AWS_DEFAULT_REGION": "us-east-1",
            "PLANNER_FUNCTION": "arn:aws:lambda:us-east-1:000000000000:function:local-planner",
            "RESEARCHER_FUNCTION": "local-researcher",
            "TRADER_FUNCTION": "local-trader",
            "SCHEDULER_ROLE_ARN": "arn:aws:iam::000000000000:role/local-scheduler",
        }
    )
    os.environ.pop("SECRET_NAMES", None)
    if pk:
        os.environ.setdefault("CLERK_ISSUER", issuer_from_publishable_key(pk))
    os.environ.setdefault("CLERK_AUTHORIZED_PARTIES", "http://localhost:5173,http://127.0.0.1:5173")


def main() -> None:
    _prepare()
    import boto3
    import uvicorn
    from moto.server import ThreadedMotoServer

    from backend.agents import planner, researcher, trader
    from backend.agents.common import setup_tracing
    from backend.shared import invoke
    from backend.shared.config import get_settings
    from backend.shared.db import Repository
    from backend.shared.local_infra import create_bucket, create_tables
    from backend.shared.memory_store import MemoryStore
    from backend.shared.models import PlannerEvent, ResearchRequest, TraderRequest

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=MOTO_PORT, verbose=False)
    server.start()
    settings = get_settings()
    create_tables(settings, boto3.client("dynamodb"))
    create_bucket(settings, boto3.client("s3"))
    boto3.client("scheduler").create_schedule_group(Name=settings.schedule_group)
    repo = Repository(settings)
    setup_tracing(repo)

    def run_researcher(event: dict[str, Any]) -> dict[str, Any]:
        req = ResearchRequest.model_validate(event)
        return asyncio.run(researcher.research(req, repo, MemoryStore(repo))).model_dump(mode="json")

    def run_trader(event: dict[str, Any]) -> dict[str, Any]:
        req = TraderRequest.model_validate(event)
        return asyncio.run(trader.run_trader(req, repo)).model_dump(mode="json")

    def run_planner(event: dict[str, Any]) -> dict[str, Any]:
        return planner.run_planner(
            PlannerEvent.model_validate(event), planner.PlannerDeps(repo=repo, settings=settings)
        )

    invoke.register_local(settings.researcher_function, run_researcher)
    invoke.register_local(settings.trader_function, run_trader)
    invoke.register_local(settings.planner_function, run_planner)

    print("Local backend: API http://127.0.0.1:8000 (data is in memory and is lost on exit)")
    try:
        uvicorn.run("backend.api.app:app", host="127.0.0.1", port=8000, log_level="info")
    finally:
        server.stop()


if __name__ == "__main__":
    main()

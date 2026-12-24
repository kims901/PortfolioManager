"""The Researcher with the real Fetch, Tavily and Memory MCP servers (LLM scripted, no network).

The scripted model writes an entity to the knowledge graph; the test then checks that the
memory file was saved to S3 for this user only and that a later run reads it back.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import boto3
import pytest
from agents.testing import ScriptedModel, assistant_message, function_call

from backend.agents import common, researcher
from backend.agents.mcp_config import NODE_MODULES
from backend.shared.config import get_settings
from backend.shared.memory_store import MemoryStore, memory_key
from backend.shared.models import ResearchRequest

pytestmark = pytest.mark.skipif(
    not (NODE_MODULES / "mcp-memory-libsql").exists() or shutil.which("node") is None,
    reason="Node MCP servers not installed (npm ci --prefix backend/mcp_servers/node)",
)

BRIEF = json.dumps({"summary": "Noted AAPL.", "findings": [], "sources": [], "as_of": "2026-12-23T00:00:00Z"})


async def test_researcher_saves_and_reloads_memory(repo, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    from backend.shared import secrets

    secrets.reset_cache()
    model = ScriptedModel(
        [
            [
                function_call(
                    "create_entities",
                    {"entities": [{"name": "AAPL", "entityType": "company", "observations": ["services growth"]}]},
                    call_id="m1",
                )
            ],
            [assistant_message(BRIEF)],
            [function_call("search_nodes", {"query": "AAPL"}, call_id="m2")],
            [assistant_message(BRIEF)],
        ]
    )
    common.set_model_override(lambda _role, _name: model)
    try:
        store = MemoryStore(repo)
        req = ResearchRequest(user_id="user_mem", run_id="r-1", request="Look at AAPL", model="amazon.nova-2-lite")
        first = await researcher.research(req, repo, store)
        assert first.ok, first.error
        s3 = boto3.client("s3", region_name="us-east-1")
        body = s3.get_object(Bucket=get_settings().memory_bucket, Key=memory_key("user_mem"))["Body"].read()
        path = Path("/tmp/pm-test-memory.db")
        path.write_bytes(body)
        conn = sqlite3.connect(path)
        assert [r[0] for r in conn.execute("SELECT name FROM entities")] == ["AAPL"]
        conn.close()
        path.unlink()

        second = await researcher.research(req.model_copy(update={"run_id": "r-2"}), repo, store)
        assert second.ok, second.error
        found = [i for i in model.calls[-1].input if isinstance(i, dict) and i.get("type") == "function_call_output"]
        assert "AAPL" in str(found[-1]["output"])
        listed = s3.list_objects_v2(Bucket=get_settings().memory_bucket, Prefix="memory/")
        assert [o["Key"] for o in listed["Contents"]] == ["memory/user_mem/memory.db"]
    finally:
        common.set_model_override(None)

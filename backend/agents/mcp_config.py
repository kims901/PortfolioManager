"""MCP server launch settings for each agent.

Every server is packaged in the Lambda image at a pinned version (see
docker/agents.Dockerfile and backend/mcp_servers/node/package-lock.json).
Nothing is downloaded with npx or uvx at runtime.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from agents.mcp import MCPServerStdio, MCPServerStdioParams, create_static_tool_filter

from backend.shared.config import MCP_SESSION_TIMEOUT_S, get_settings
from backend.shared.secrets import get_secret

REPO_ROOT = Path(__file__).resolve().parents[2]
NODE_MODULES = Path(os.getenv("MCP_NODE_MODULES", str(REPO_ROOT / "backend/mcp_servers/node/node_modules")))
NODE_BIN = os.getenv("NODE_BIN", "node")
MASSIVE_BIN = os.getenv("MCP_MASSIVE_BIN", str(REPO_ROOT / ".mcp-massive/bin/mcp_massive"))

# Only these variables reach a server process, plus what each server needs.
_PASS_THROUGH = (
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "ACCOUNTS_TABLE",
    "TRADES_TABLE",
    "HISTORY_TABLE",
    "STRATEGIES_TABLE",
    "RUNS_TABLE",
    "LOGS_TABLE",
    "LIMITS_TABLE",
    "LOCAL_MODE",
    "PYTHONPATH",
    "AWS_ENDPOINT_URL",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
)


def _base_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in _PASS_THROUGH if k in os.environ}
    env.setdefault("PYTHONPATH", str(REPO_ROOT))
    env["SECRET_ARNS"] = ""  # servers never read Secrets Manager; they get only the keys passed below
    return env


def _python(module: str, env: dict[str, str]) -> MCPServerStdioParams:
    return MCPServerStdioParams(command=sys.executable, args=["-m", module], cwd=str(REPO_ROOT), env=env)


def _node(package_entry: str, env: dict[str, str]) -> MCPServerStdioParams:
    return MCPServerStdioParams(command=NODE_BIN, args=[str(NODE_MODULES / package_entry)], env=env)


def researcher_servers(memory_db: Path) -> list[MCPServerStdio]:
    fetch = MCPServerStdio(
        _python("backend.mcp_servers.fetch_server", _base_env()),
        name="fetch",
        client_session_timeout_seconds=MCP_SESSION_TIMEOUT_S,
        cache_tools_list=True,
    )
    search = MCPServerStdio(
        _node("tavily-mcp/build/index.js", {"TAVILY_API_KEY": get_secret("TAVILY_API_KEY"), "PATH": "/usr/bin:/bin"}),
        name="tavily",
        client_session_timeout_seconds=MCP_SESSION_TIMEOUT_S,
        cache_tools_list=True,
        tool_filter=create_static_tool_filter(allowed_tool_names=["tavily_search"]),
    )
    memory = MCPServerStdio(
        _node("mcp-memory-libsql/dist/index.js", {"LIBSQL_URL": f"file:{memory_db}", "PATH": "/usr/bin:/bin"}),
        name="memory",
        client_session_timeout_seconds=MCP_SESSION_TIMEOUT_S,
        cache_tools_list=True,
    )
    return [fetch, search, memory]


def trader_servers(user_id: str, run_id: str) -> list[MCPServerStdio]:
    env = _base_env() | {"PM_USER_ID": user_id, "PM_RUN_ID": run_id}
    massive_key = get_secret("MASSIVE_API_KEY")
    if massive_key:
        env["MASSIVE_API_KEY"] = massive_key
    accounts = MCPServerStdio(
        _python("backend.mcp_servers.accounts_server", env),
        name="accounts",
        client_session_timeout_seconds=MCP_SESSION_TIMEOUT_S,
        cache_tools_list=True,
        use_structured_content=True,
    )
    push_env = env | {"PUSHOVER_TOKEN": get_secret("PUSHOVER_TOKEN")}
    push = MCPServerStdio(
        _python("backend.mcp_servers.push_server", push_env),
        name="push",
        client_session_timeout_seconds=MCP_SESSION_TIMEOUT_S,
        cache_tools_list=True,
    )
    if massive_key:
        market = MCPServerStdio(
            MCPServerStdioParams(
                command=MASSIVE_BIN, args=[], env={"MASSIVE_API_KEY": massive_key, "PATH": "/usr/bin:/bin"}
            ),
            name="massive",
            client_session_timeout_seconds=MCP_SESSION_TIMEOUT_S,
            cache_tools_list=True,
        )
    else:
        market = MCPServerStdio(
            _python("backend.mcp_servers.market_server", env),
            name="market",
            client_session_timeout_seconds=MCP_SESSION_TIMEOUT_S,
            cache_tools_list=True,
        )
    return [accounts, push, market]


def market_is_live() -> bool:
    return bool(get_secret("MASSIVE_API_KEY"))


__all__ = ["researcher_servers", "trader_servers", "market_is_live", "get_settings"]

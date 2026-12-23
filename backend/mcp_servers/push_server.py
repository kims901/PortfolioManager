"""Push Notification MCP server (Pushover). Optional.

Uses the app's PUSHOVER_TOKEN and the user's own Pushover user key from their
settings. If either is missing the tool reports that nothing was sent.
"""

from __future__ import annotations

import os

import httpx
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from backend.shared.db import Repository
from backend.shared.secrets import get_secret

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
MAX_PUSHES_PER_RUN = 3

mcp = MCPServer("push_server")
_sent = 0


class PushResult(BaseModel):
    sent: bool
    message: str


def send_push(user_key: str, token: str, message: str, client: httpx.Client | None = None) -> PushResult:
    global _sent
    if not token or not user_key:
        return PushResult(sent=False, message="Push notifications are not set up for this user; skipped.")
    if _sent >= MAX_PUSHES_PER_RUN:
        return PushResult(sent=False, message="Push limit for this run reached; skipped.")
    http = client or httpx.Client(timeout=10)
    try:
        r = http.post(
            PUSHOVER_URL,
            data={
                "user": user_key,
                "token": token,
                "message": message[:1000],
                "title": "Portfolio Manager (simulated)",
            },
        )
        ok = r.status_code == 200
    except httpx.HTTPError:
        ok = False
    if ok:
        _sent += 1
    return PushResult(sent=ok, message="Push notification sent" if ok else "Push notification failed")


@mcp.tool()
def push(message: str = Field(description="A brief message to push")) -> PushResult:
    """Send a push notification with this brief message"""
    account = Repository().find_account(os.environ["PM_USER_ID"]) or {}
    return send_push(str(account.get("pushover_user_key") or ""), get_secret("PUSHOVER_TOKEN"), message)


if __name__ == "__main__":
    mcp.run(transport="stdio")

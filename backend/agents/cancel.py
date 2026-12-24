"""Cancelling a run that is in progress.

The API marks the run (``status="cancelled"``, ``cancel_requested=True``) and frees the run
lock, so Run now works again at once. The agents notice through ``CancelHooks``: before every
model call and every tool call (a trade included) they read the run record and stop with
``RunCancelled`` if it was cancelled. The Planner checks between its steps. A trade that was
already being saved when the user cancelled still completes; no new one starts after that.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agents import RunHooks

from backend.shared.db import Repository


class RunCancelled(RuntimeError):
    """The user cancelled the run; the agent stops without finishing."""


def is_cancelled(repo: Repository, user_id: str, run_id: str | None) -> bool:
    if not run_id:
        return False
    run = repo.get_run(user_id, run_id)
    return bool(run and run.get("cancel_requested"))


class CancelHooks(RunHooks[Any]):
    """Stops an agent run at its next model or tool call once the run is cancelled."""

    def __init__(self, repo: Repository, user_id: str, run_id: str | None):
        self.repo = repo
        self.user_id = user_id
        self.run_id = run_id

    async def _check(self) -> None:
        if await asyncio.to_thread(is_cancelled, self.repo, self.user_id, self.run_id):
            raise RunCancelled("the run was cancelled")

    async def on_llm_start(self, context: Any, agent: Any, system_prompt: Any, input_items: Any) -> None:
        await self._check()

    async def on_tool_start(self, context: Any, agent: Any, tool: Any) -> None:
        await self._check()

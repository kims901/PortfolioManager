# 3. Run and debug

## Start the app

1. In VS Code, open the repo, then **Run and Debug**, and start **Backend: local server**
   (or run `uv run python -m backend.local_server` in a terminal). The API listens on port 8000.
2. In a terminal:

   ```bash
   cd frontend && npm run dev
   ```

3. Open `http://localhost:5173` and sign in. The first time, pick a starting style.
4. On the Settings page, pick the models for the Planner, Researcher and Trader
   ([step 2](2_AWS_PROFILE_AND_BEDROCK.md#pick-the-models-for-a-local-run)).
5. Click **Run now**, then **Start run** in the window. You can pick trade or rebalance for
   that one run. The window polls the run every 15 s.

The API, Planner, Researcher and Trader all run in that one debugger: the Planner in a
background thread (`backend/shared/invoke.py:171`), and the Researcher and Trader as plain
function calls registered in `backend/local_server.py:91-93`. So a breakpoint anywhere in them
stops the run.

## Where to put breakpoints

| Stop at | File and line | What you see there |
| --- | --- | --- |
| Start run arrives | `backend/api/app.py:420` | The verified user and their account |
| Stale runs closed | `app.py:165` | A run the API is about to mark `stale` |
| The Planner is started | `backend/shared/invoke.py:171` | The payload handed to the Planner thread |
| Planner begins | `backend/agents/planner.py:177` | The event, before the first cancel check |
| Models picked | `planner.py:215-216` | `premium`, `model`, `researcher_model`, `planner_model`, `mode` |
| Focus chosen | `planner.py:260` (fallback `264`) | `focus`, the Planner's `ResearchFocus` |
| Research back | `planner.py:288` | `research.ok`, `research.error`, `research.brief` |
| Trader back | `planner.py:327` | `trader.ok`, `trader.error_type`, `trader.trades` |
| Any run failure | `planner.py:373` | The exception and `stage` |
| A cancel is noticed | `backend/agents/cancel.py:41` and `planner.py:173` | Which call the agent was about to make |
| Researcher agent | `backend/agents/researcher.py:73` and `127` | `req.request`; the parsed brief |
| Trader agent | `backend/agents/trader.py:143` and `167` | The prompt message; the `TraderResponse` |
| Follow-up research | `trader.py:64` | What the Trader asked and why it was refused |
| Every model call | `backend/shared/bedrock.py:136` | The Converse request (condition, to stop for one model only: `self.option.id == "openai.gpt-oss-120b"`) |
| Every agent error | `backend/agents/common.py:121` | The raw exception before it becomes an `error_type` |

## Four things to know while debugging

- **Timers keep running.** The focus call gives up after 45 s, each model call after 90 s, the Researcher after 170 s and the Planner after 855 s from its start, whether or not you are paused, and a run with no progress for 20 minutes is closed as `stale` at the next Start run. For long sessions raise `PLANNER_FOCUS_TIMEOUT_S`, `MODEL_CALL_TIMEOUT_S`, `RESEARCHER_AGENT_TIMEOUT_S` and `TRADER_LAMBDA_TIMEOUT_S` in `backend/shared/config.py` on your machine, and don’t commit it.
- **The window hides the real error.** A failed run shows “Something went wrong with this run. Please call support at …”; the actual error is in the terminal (`run failed`, `research failed` or `trader failed` lines) and in the run record’s `error` field.
- **MCP servers are separate processes.** The Python ones (`backend/mcp_servers/`) are started by the agents as child processes, and VS Code's Python debugger follows child processes by default (`subProcess` is on), so breakpoints there stop too; each server shows as its own entry in the Call Stack. The Node servers (Tavily, Memory) and Massive's server are not Python, so this debugger doesn't stop in them.
- **SDK code is skipped.** The launch config has `"justMyCode": true`; set it to `false` to step into the Agents SDK’s loop.

## Read one run’s logs locally

Every line is JSON on the terminal. Save and filter them (needs `jq`, `brew install jq`):

```bash
uv run python -m backend.local_server 2>&1 | tee /tmp/pm.log
grep '"run_id": "r-PASTE"' /tmp/pm.log | jq -c '{time, component, span, message, duration_ms, outcome, error_type}'
```

The run ID is in the `POST /api/runs` response in the browser’s Network tab, and on every line of `GET /api/runs`.

## Run a whole run without the browser

This calls the same `run_planner` the Lambda calls, with the Researcher and Trader in the same process, so every breakpoint above works in one debugger. Start it from VS Code with a launch entry like the one below, or run `PYTHONPATH=. uv run python ~/pm-debug/planner_once.py user_YOURID trade` from the repo root. The mode argument is optional.

```python
import asyncio, sys
from backend.local_server import _prepare
_prepare()  # the local server's settings: LOCAL_MODE, moto on :5005, your Bedrock profile

from backend.agents import planner
from backend.agents.common import setup_tracing
from backend.agents.researcher import research
from backend.agents.trader import run_trader
from backend.shared import invoke
from backend.shared.config import get_settings
from backend.shared.db import Repository, new_id
from backend.shared.memory_store import MemoryStore
from backend.shared.models import PlannerEvent, ResearchRequest, TraderRequest

settings = get_settings()
repo = Repository(settings)
setup_tracing(repo)
# the Researcher and Trader run in this process, as plain function calls
invoke.register_local(settings.researcher_function, lambda e: asyncio.run(
    research(ResearchRequest.model_validate(e), repo, MemoryStore(repo))).model_dump(mode="json"))
invoke.register_local(settings.trader_function, lambda e: asyncio.run(
    run_trader(TraderRequest.model_validate(e), repo)).model_dump(mode="json"))

user_id = sys.argv[1]
mode = sys.argv[2] if len(sys.argv) > 2 else None  # trade or rebalance; left out = the account's next_mode
event = PlannerEvent(user_id=user_id, trigger="run_now", run_id=new_id("r-"), mode=mode)
print(planner.run_planner(event, planner.PlannerDeps(repo=repo, settings=settings)))
```

```json
{
  "name": "Debug: one Run now (planner_once)",
  "type": "debugpy",
  "request": "launch",
  "program": "${env:HOME}/pm-debug/planner_once.py",
  "args": ["user_YOURID", "trade"],
  "cwd": "${workspaceFolder}",
  "env": {"PYTHONPATH": "${workspaceFolder}"},
  "justMyCode": false
}
```

The run shows up in the browser's activity list like any other, because it writes to the same in-memory tables.

## Run the Researcher alone

With the local server running (it owns the in-memory AWS), save this outside the repo, for example `~/pm-debug/research_once.py`, and run `PYTHONPATH=. uv run python ~/pm-debug/research_once.py user_YOURID "Latest news on NVDA"` from the repo root. Your Clerk user ID (`user_…`) is in the Clerk dashboard under Users.

```python
import asyncio, sys
from backend.local_server import _prepare
_prepare()  # the local server's settings: LOCAL_MODE, moto on :5005, your Bedrock profile

from backend.agents.common import setup_tracing
from backend.agents.researcher import research
from backend.shared.db import Repository
from backend.shared.memory_store import MemoryStore
from backend.shared.models import ResearchRequest

repo = Repository()
setup_tracing(repo)
req = ResearchRequest(user_id=sys.argv[1], run_id="r-debug-research",
                      request=sys.argv[2] if len(sys.argv) > 2 else "Latest news on NVDA and AMD.",
                      model="openai.gpt-oss-120b")  # any model your account can call
print(asyncio.run(research(req, repo, MemoryStore(repo))).model_dump_json(indent=2))
```

## Run the Trader alone

This reuses the brief of an earlier run (pass your user ID and that run’s ID). Trades land in your local account, so the page shows them. Run it the same way: `PYTHONPATH=. uv run python ~/pm-debug/trade_once.py user_YOURID r-RUNID`.

```python
import asyncio, sys, time
from backend.local_server import _prepare
_prepare()

from backend.agents.common import setup_tracing
from backend.agents.researcher import research
from backend.agents.trader import run_trader
from backend.shared import invoke
from backend.shared.config import get_settings
from backend.shared.db import Repository
from backend.shared.memory_store import MemoryStore
from backend.shared.models import ResearchBrief, ResearchRequest, TraderRequest

user_id, run_id = sys.argv[1], sys.argv[2]
repo = Repository()
setup_tracing(repo)
# the Trader's follow-up research runs in this process too
invoke.register_local(get_settings().researcher_function, lambda e: asyncio.run(
    research(ResearchRequest.model_validate(e), repo, MemoryStore(repo))).model_dump(mode="json"))
brief = ResearchBrief.model_validate(repo.get_run(user_id, run_id)["brief"])
req = TraderRequest(user_id=user_id, run_id=f"{run_id}-retrade", mode="trade",
                    model="openai.gpt-oss-120b", researcher_model="openai.gpt-oss-120b",
                    brief=brief, deadline_epoch=time.time() + 480)
print(asyncio.run(run_trader(req, repo)).model_dump_json(indent=2))
```

The scripts were checked against `main` at fdd2bde (Dec 31, 2026). **The Planner alone**, with the Researcher and Trader stubbed, is what `backend/tests/test_planner.py` does: `uv run pytest backend/tests/test_planner.py -q`, or run one test under the “Backend: tests” launch config.


Back to the [start](README.md).

## Live dashboard refresh

While the dashboard is open and visible, it calls `GET /api/portfolio` every
`DASHBOARD_REFRESH_SECONDS` (30 by default, from `.env`) while the market is open, and every 5
minutes while it's closed. With simulated prices the market always counts as open. Each refresh
updates the value, the cards, the holdings and the allocation, and adds a dashed live point to the
chart. Nothing is saved: the solid line is still the history saved after trades and runs, and the
dashed points are gone after a reload.

To watch it, open the browser's developer tools, Network tab, and filter on `portfolio`. To change
the interval, edit `DASHBOARD_REFRESH_SECONDS` in `.env` and restart the local server; the page
picks up the new value from its next call. A breakpoint at `backend/api/app.py` in `portfolio()`
stops on every refresh, and `backend/shared/market_data.py` in `get_price()` shows whether a price
came from the cache (`_cached`) or from Massive.

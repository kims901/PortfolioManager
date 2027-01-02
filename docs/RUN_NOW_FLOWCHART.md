# Run now flowchart

What happens after a click on **Run now**, as boxes and arrows. Gray boxes are the browser and the API, purple boxes are the agents, coral boxes are where a run stops, and green is a finished run. For file, function and line numbers, see [RUN_NOW_DEBUG_GUIDE.md](RUN_NOW_DEBUG_GUIDE.md).

```mermaid
flowchart TD
    A["Run now, then Start run<br/><small>Browser sends POST /api/runs</small>"]
    B{"Signed in and onboarded?<br/><small>API checks the Clerk token</small>"}
    C{"Another run active?<br/><small>Stale runs closed first</small>"}
    D{"Market open?<br/><small>Checked only with live prices<br/>and RUN_NOW_WHEN_MARKET_IS_CLOSED off</small>"}
    E{"Under the run limits?<br/><small>6 an hour, 24 a day</small>"}
    F["Save run as queued<br/><small>Start Planner (async), answer 202</small>"]
    G{"Planner: checks and lock<br/><small>Premium, market, lock, daily cap</small>"}
    H["Planner: choose focus<br/><small>One Bedrock call, 45 s</small>"]
    I{"Researcher: write the brief<br/><small>Tavily, Fetch, memory</small>"}
    J{"Trader: trade or hold<br/><small>Prices, trades, 1 follow-up</small>"}
    K(["Succeeded<br/><small>Appraisal saved, lock freed</small>"])

    X1["401 or 409<br/><small>Sign in or pick a style</small>"]
    X2["409<br/><small>Run in progress</small>"]
    X3["409<br/><small>Market is closed</small>"]
    X4["429<br/><small>Limit reached</small>"]
    X5["Skipped<br/><small>Or cancelled</small>"]
    X6["Research failed<br/><small>No trades this run</small>"]
    X7["Failed<br/><small>Error saved on the run</small>"]

    A --> B
    B -- yes --> C
    B -- no --> X1
    C -- no --> D
    C -- yes --> X2
    D -- "yes, or setting on" --> E
    D -- no --> X3
    E -- yes --> F
    E -- no --> X4
    F --> G
    G -- ok --> H
    G -- stop --> X5
    H --> I
    I -- brief --> J
    I -- no brief --> X6
    J -- ok --> K
    J -- error --> X7

    classDef api fill:#EFEFEF,stroke:#5E5E5E,color:#2C2C2C
    classDef agent fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef stop fill:#FAECE7,stroke:#993C1D,color:#4A1B0C
    classDef done fill:#E1F5EE,stroke:#0F6E56,color:#04342C
    class A,B,C,D,E,F api
    class G,H,I,J agent
    class X1,X2,X3,X4,X5,X6,X7 stop
    class K done
```

With `RUN_NOW_WHEN_MARKET_IS_CLOSED` on (the default), Run now starts whether or not the market is open. With live prices and the market closed, the Trader is told so and trades at the latest prices Massive has (usually the last close, or a later after-hours trade). Scheduled runs follow `RUN_EVEN_WHEN_MARKET_IS_CLOSED` (off by default, so they are `skipped_market_closed`).

At any step, **Cancel run** marks the run `cancelled` and frees the lock; each agent stops at its next model or tool call. A run with no progress for 20 minutes is closed as `failed` with `error_type: stale` the next time the API looks at your runs.

// Demo mode for the Run now window: a sample run that plays in the browser alone. It calls no
// API, so nothing reaches AWS or Bedrock and no trades are made. `demoSnapshot` gives the run
// and its activity at a moment of the replay; `useDemoRun` plays it in real time.

import { useCallback, useEffect, useState } from "react";
import type { AgentId, Run, RunEvent } from "./api";

export const DEMO_RUN_ID = "demo";

type Step = [at: number, agent: AgentId, kind: string, tool: string | null, phase: "start" | "end" | null, message: string];

const s = (...step: Step): Step => step;
const tool = (start: number, end: number, agent: AgentId, name: string): Step[] => [
  s(start, agent, "function", name, "start", `Started function ${name}`),
  s(end, agent, "function", name, "end", `Ended function ${name}`),
];
const think = (start: number, end: number, agent: AgentId): Step[] => [
  s(start, agent, "generation", null, "start", "Started generation"),
  s(end, agent, "generation", null, "end", "Ended generation"),
];

// Seconds from the start of the replay.
const STEPS: Step[] = [
  s(0.4, "planner", "trace", null, null, "Run started (trade)"),
  s(0.6, "planner", "trace", null, null, "Started: plan"),
  ...think(0.8, 3.6, "planner"),
  s(3.8, "planner", "trace", null, null, "Chose what to research"),
  s(4.4, "researcher", "trace", null, null, "Started: research-initial"),
  ...think(4.6, 5.8, "researcher"),
  ...tool(6.0, 6.8, "researcher", "search_nodes"),
  ...think(7.0, 8.2, "researcher"),
  ...tool(8.4, 11.0, "researcher", "tavily_search"),
  ...tool(11.4, 13.8, "researcher", "fetch"),
  ...tool(14.2, 16.4, "researcher", "fetch"),
  ...think(16.6, 18.6, "researcher"),
  ...tool(18.8, 19.6, "researcher", "create_entities"),
  s(20.6, "trader", "trace", null, null, "Started: trade-run"),
  ...think(20.8, 22.4, "trader"),
  ...tool(22.6, 23.2, "trader", "get_holdings"),
  ...tool(23.4, 24.4, "trader", "lookup_share_price"),
  ...tool(24.6, 25.6, "trader", "lookup_share_price"),
  ...think(25.8, 27.6, "trader"),
  ...tool(27.8, 28.6, "trader", "buy_shares"),
  s(28.4, "trader", "account", null, null, "Bought 3 AVGO @ $236.10 (demo)"),
  ...tool(29.0, 29.8, "trader", "sell_shares"),
  s(29.6, "trader", "account", null, null, "Sold 2 NVDA @ $188.40 (demo)"),
  ...tool(30.2, 30.8, "trader", "push"),
  ...think(31.0, 32.8, "trader"),
].sort((a, b) => a[0] - b[0]);

const FOCUS_AT = 3.8;
const BRIEF_AT = 20.4;
export const DEMO_LENGTH_S = 33.4;

const FOCUS = {
  focus: "Large chip makers after this week's earnings, and whether to add to NVDA or trim it.",
  symbols: ["NVDA", "AVGO", "AMD"],
  reason: "Demo focus",
};
const BRIEF = {
  summary:
    "Chip demand from data centers stayed strong last quarter; two of three large makers raised guidance, while PC chips stayed flat.",
  findings: [],
  sources: [
    { title: "Demo source 1", url: "", date: "" },
    { title: "Demo source 2", url: "", date: "" },
    { title: "Demo source 3", url: "", date: "" },
    { title: "Demo source 4", url: "", date: "" },
  ],
  as_of: "",
};
const APPRAISAL =
  "Bought 3 AVGO and trimmed 2 NVDA to keep any one stock under 20% of the portfolio. Cash stays near 15% for dips.";

export function demoSnapshot(
  elapsedS: number,
  startedAtMs: number,
  cancelledAtS: number | null = null,
): { run: Run; events: RunEvent[] } {
  const t = cancelledAtS === null ? elapsedS : Math.min(elapsedS, cancelledAtS);
  const iso = (s: number) => new Date(startedAtMs + s * 1000).toISOString();
  const events: RunEvent[] = STEPS.filter((s) => s[0] <= t).map(([at, agent, kind, toolName, phase, message]) => ({
    at: iso(at),
    agent,
    kind,
    tool: toolName,
    phase,
    message,
  }));
  const agent: AgentId = t < FOCUS_AT ? "planner" : t < BRIEF_AT ? "researcher" : "trader";
  const finished = cancelledAtS === null && t >= DEMO_LENGTH_S;
  const status = cancelledAtS !== null ? "cancelled" : finished ? "succeeded" : t < 0.3 ? "queued" : "running";
  const run: Run = {
    run_id: DEMO_RUN_ID,
    status,
    agent,
    mode: "trade",
    trigger: "demo",
    model: "Demo model",
    researcher_model: "Demo model",
    created_at: iso(0),
    started_at: iso(0.3),
    finished_at: finished || cancelledAtS !== null ? iso(t) : null,
    focus: t >= FOCUS_AT ? FOCUS : null,
    brief: t >= BRIEF_AT ? BRIEF : null,
    appraisal: finished ? APPRAISAL : null,
    error: cancelledAtS !== null ? "You stopped the demo run." : null,
    trades: finished ? 2 : null,
    followups: finished ? 0 : null,
    tokens: null,
    duration_s: finished ? DEMO_LENGTH_S : null,
  };
  return { run, events };
}

// Plays the demo in real time while `active`. Cancel freezes it as a cancelled run; replay
// starts it again.
export function useDemoRun(active: boolean) {
  const [startedAt, setStartedAt] = useState(() => Date.now());
  const [now, setNow] = useState(() => Date.now());
  const [cancelledAt, setCancelledAt] = useState<number | null>(null);
  const elapsed = (now - startedAt) / 1000;
  const running = active && cancelledAt === null && elapsed < DEMO_LENGTH_S;

  useEffect(() => {
    if (!running) return;
    const t = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(t);
  }, [running]);

  const replay = useCallback(() => {
    const t = Date.now();
    setStartedAt(t);
    setNow(t);
    setCancelledAt(null);
  }, []);
  const cancel = useCallback(() => setCancelledAt((Date.now() - startedAt) / 1000), [startedAt]);

  return { ...demoSnapshot(elapsed, startedAt, cancelledAt), replay, cancel };
}

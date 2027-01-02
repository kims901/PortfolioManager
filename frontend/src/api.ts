// Typed client for the Portfolio Manager API. Every call sends the Clerk session token
// made from the JWT template whose audience API Gateway checks.

import { useAuth } from "@clerk/react";
import { useCallback } from "react";

export const JWT_TEMPLATE = import.meta.env.VITE_CLERK_JWT_TEMPLATE || "portfolio-manager";

// A run either looks for new trades or rebalances the holdings toward the strategy.
export type RunMode = "trade" | "rebalance";

export interface Holding {
  symbol: string;
  quantity: number;
  price: number | null;
  avg_cost: number;
  cost: number;
  market_value: number | null;
  unrealized_pnl: number | null;
}

export interface ActiveRun {
  run_id: string;
  status: string;
  mode?: string;
}

export interface Portfolio {
  onboarded: boolean;
  style: string | null;
  model: string;
  model_label: string;
  researcher_model: string;
  researcher_model_label: string;
  planner_model?: string;
  planner_model_label?: string;
  cash: number;
  portfolio_value: number;
  starting_cash?: number;
  pnl: number;
  total_return_pct: number;
  holdings: Holding[];
  prices_unavailable: string[];
  time_series: { t: string; value: number }[];
  strategy: string;
  strategy_version: number;
  latest_appraisal: string;
  next_mode: RunMode;
  market: { source: "massive" | "simulator"; is_market_open: boolean; run_now_when_closed?: boolean };
  active_run: ActiveRun | null;
}

export interface Trade {
  trade_id: string;
  symbol: string;
  side: "buy" | "sell";
  quantity: number;
  price: number;
  total: number;
  realized_pnl: number | null;
  rationale: string;
  timestamp: string;
  run_id: string | null;
}

export interface LogRow {
  datetime: string;
  type: string;
  message: string;
  color: string;
  run_id: string | null;
}

export interface Activity {
  logs: LogRow[];
  active_run: ActiveRun | null;
}

export interface StrategyVersion {
  version: number;
  strategy: string;
  reason: string;
  run_id: string | null;
  created_at: string;
  portfolio_value: number | null;
  source: string;
}

export interface StrategyResponse {
  current: string;
  version: number;
  history: StrategyVersion[];
}

export interface ScheduleConfig {
  enabled: boolean;
  kind: "interval" | "cron";
  minutes: number | null;
  cron: string | null;
  timezone: string;
  updated_at?: string | null;
  planner_model?: string | null; // models for scheduled runs
  trader_model?: string | null;
  researcher_model?: string | null;
}

export interface Preset {
  id: string;
  label: string;
  kind: "interval" | "cron";
  minutes?: number;
  cron?: string;
}

export interface ScheduleResponse {
  config: ScheduleConfig | null;
  is_premium?: boolean;
  models?: ModelChoice[];
  planner_model?: string; // the models scheduled runs will use now
  trader_model?: string;
  researcher_model?: string;
  next_run: string | null;
  presets: Preset[];
  default_minutes: number;
  min_minutes: number;
  runs_today: number;
  daily_cap: number;
}

export interface Brief {
  summary: string;
  findings: { claim: string; symbols: string[]; source_index: number | null }[];
  sources: { title: string; url: string; date: string }[];
  as_of: string;
}

export type AgentId = "planner" | "researcher" | "trader";

export interface Run {
  run_id: string;
  status: string;
  agent?: AgentId | null; // the agent working now, or the one that failed
  mode: string | null;
  trigger: string | null;
  model: string | null;
  researcher_model?: string | null;
  planner_model?: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  focus: { focus: string; symbols: string[]; reason: string } | null;
  brief: Brief | null;
  appraisal: string | null;
  error: string | null;
  error_type?: string | null;
  trades: number | null;
  followups: number | null;
  tokens: number | null;
  duration_s: number | null;
}

// One step an agent took in a run (GET /api/runs/{id}/events): a tool call (by name only),
// a model call, a trade or one of the Planner's own steps.
export interface RunEvent {
  at: string;
  agent: AgentId;
  kind: string; // function, generation, agent, trace, account, mcp_tools
  tool: string | null;
  phase: "start" | "end" | null;
  message: string;
}

// A run's trace (GET /api/runs/{id}/trace): the run, its agent Lambda calls, steps, agents,
// model calls and tool calls, in tree order. Names, timings and token counts only.
export type TraceKind = "run" | "lambda" | "step" | "agent" | "llm" | "tool";

export interface TraceSpan {
  id: string;
  parent_id: string | null;
  depth: number;
  kind: TraceKind;
  name: string;
  model: string | null; // the Bedrock model ID of a model call
  server: string | null; // the MCP server of a tool call
  tokens: number | null;
  error: boolean;
  start_ms: number; // from the start of the trace
  duration_ms: number | null; // null while the span is still going
}

export interface TraceCount {
  count: number;
  names: string[];
}

export interface RunTrace {
  run_id: string;
  status: string;
  active: boolean;
  spans: TraceSpan[];
  summary: {
    duration_ms: number;
    agents: TraceCount;
    lambdas: TraceCount;
    llm_calls: TraceCount;
    tool_calls: TraceCount;
    tokens: number;
    errors: number;
  } | null;
}

export interface ModelChoice {
  id: string;
  label: string;
  provider?: string; // Amazon, OpenAI or DeepSeek; the dropdowns group by it
  premium_only?: boolean; // only premium users may pick it
  allowed?: boolean; // false: shown, but this user can't pick it here
}

export interface UserSettings {
  use_many_models: boolean;
  is_premium?: boolean;
  planner_model: string;
  trader_model: string;
  researcher_model: string;
  models: ModelChoice[];
  pushover_configured: boolean;
  push_available: boolean;
}

export interface StyleOption {
  id: string;
  label: string;
  summary: string;
  strategy?: string;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export const SERVER_UNREACHABLE = "Could not reach the server. Check that the backend is running";

export type Fetcher = <T>(path: string, init?: RequestInit) => Promise<T>;

export async function request<T>(token: string | null, path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body) headers.set("Content-Type", "application/json");
  let r: Response;
  try {
    r = await fetch(path, { ...init, headers });
  } catch {
    throw new ApiError(0, SERVER_UNREACHABLE);
  }
  if (!r.ok) {
    // A 5xx with no JSON body usually means the dev proxy could not reach the backend.
    let detail = r.status >= 500 ? `${SERVER_UNREACHABLE} (${r.status})` : `Request failed (${r.status})`;
    try {
      const body = await r.json();
      if (typeof body?.detail === "string") detail = body.detail;
      else if (Array.isArray(body?.detail) && body.detail[0]?.msg) detail = String(body.detail[0].msg);
    } catch {
      /* not JSON */
    }
    throw new ApiError(r.status, detail);
  }
  return (await r.json()) as T;
}

/** Returns a fetch function that attaches a fresh Clerk token to each request. */
export function useApi(): Fetcher {
  const { getToken } = useAuth();
  return useCallback(
    async <T,>(path: string, init?: RequestInit) => {
      const token = await getToken({ template: JWT_TEMPLATE });
      return request<T>(token, path, init);
    },
    [getToken],
  );
}

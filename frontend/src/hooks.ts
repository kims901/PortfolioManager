// Data hooks. The portfolio re-prices every DASHBOARD_REFRESH_SECONDS (30 s by default; the API
// sends it as refresh_seconds, so changing it needs no rebuild) while the market is open, and every
// 5 minutes while it's closed, when prices don't move. Trades refresh every 30 s. Both pause while
// a run works (the run's end refreshes them) and in background tabs (TanStack Query pauses interval
// refetches there by default). Activity polls every 20 s, and only while a run is active; the Run
// now window polls the run and its events every 15 s. One tab watching a run stays near 20 requests
// a minute, under the API's per-user limit of 25 (API_REQUESTS_PER_MINUTE).

import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  useApi,
  type Activity,
  type Portfolio,
  type Run,
  type RunEvent,
  type RunMode,
  type ScheduleConfig,
  type ScheduleResponse,
  type StrategyResponse,
  type StyleOption,
  type Trade,
  type UserSettings,
} from "./api";

export const PORTFOLIO_REFRESH_MS = 30_000; // until the API says otherwise (refresh_seconds)
export const MARKET_CLOSED_REFRESH_MS = 300_000;
export const TRADES_REFRESH_MS = 30_000;
export const ACTIVITY_POLL_MS = 20_000;

function runActive(qc: QueryClient): boolean {
  return !!qc.getQueryData<Activity>(["activity"])?.active_run;
}

// Trades refresh on a timer only while no run is active.
function refreshUnlessRunning(qc: QueryClient) {
  return () => (runActive(qc) ? false : TRADES_REFRESH_MS);
}

// The portfolio re-prices at the API's interval while the market is open, slowly while it's closed
// (to notice the open and runs that start), and not at all while a run works.
export function portfolioRefreshMs(portfolio: Portfolio | undefined, running: boolean): number | false {
  if (running || portfolio?.active_run) return false;
  if (portfolio?.market?.is_market_open === false) return MARKET_CLOSED_REFRESH_MS;
  const seconds = portfolio?.refresh_seconds;
  return seconds && seconds > 0 ? seconds * 1000 : PORTFOLIO_REFRESH_MS;
}

// Live chart points: the value from each refresh, kept in this tab only and never saved (the
// history table only gains points after trades and runs). They reset on reload, and points older
// than the newest saved one are dropped, since the saved line already covers that time.
export interface ValuePoint {
  t: string;
  value: number;
}
const MAX_LIVE_POINTS = 1000;
let live: { account: string; points: ValuePoint[] } = { account: "", points: [] };

function accountKey(p: Portfolio): string {
  return `${p.starting_cash ?? ""}|${p.time_series?.[0]?.t ?? ""}`;
}

export function recordLiveValue(p: Portfolio, at: Date = new Date()): void {
  const key = accountKey(p);
  if (live.account !== key) live = { account: key, points: [] };
  // Only a full, current valuation: not during a run, not with a price missing, not while closed.
  if (p.active_run || p.prices_unavailable?.length || p.market?.is_market_open === false) return;
  if (typeof p.portfolio_value !== "number") return;
  live.points.push({ t: at.toISOString(), value: p.portfolio_value });
  if (live.points.length > MAX_LIVE_POINTS) live.points.splice(0, live.points.length - MAX_LIVE_POINTS);
}

export function liveValues(p: Portfolio): ValuePoint[] {
  if (live.account !== accountKey(p)) return [];
  const saved = p.time_series ?? [];
  const lastSaved = saved.length ? new Date(saved[saved.length - 1].t).getTime() : -Infinity;
  return live.points.filter((pt) => new Date(pt.t).getTime() > lastSaved);
}

export function resetLiveValues(): void {
  live = { account: "", points: [] };
}

export function usePortfolio() {
  const api = useApi();
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["portfolio"],
    queryFn: async () => {
      const portfolio = await api<Portfolio>("/api/portfolio");
      recordLiveValue(portfolio);
      return portfolio;
    },
    refetchInterval: (query) => portfolioRefreshMs(query.state.data, runActive(qc)),
    refetchIntervalInBackground: false,
  });
}

export function useTrades(limit = 30) {
  const api = useApi();
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["trades", limit],
    queryFn: () => api<Trade[]>(`/api/trades?limit=${limit}`),
    refetchInterval: refreshUnlessRunning(qc),
    refetchIntervalInBackground: false,
  });
}

export function useActivity() {
  const api = useApi();
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["activity"],
    queryFn: async () => {
      const wasRunning = !!qc.getQueryData<Activity>(["activity"])?.active_run;
      const activity = await api<Activity>("/api/activity?last_n=60");
      // A run just ended (a scheduled one too): portfolio and trades start refreshing again.
      if (wasRunning && !activity.active_run) {
        for (const key of ["portfolio", "trades"]) void qc.invalidateQueries({ queryKey: [key] });
      }
      return activity;
    },
    refetchInterval: (query) => (query.state.data?.active_run ? ACTIVITY_POLL_MS : false),
    refetchIntervalInBackground: false,
  });
}

export function useStrategy() {
  const api = useApi();
  return useQuery({ queryKey: ["strategy"], queryFn: () => api<StrategyResponse>("/api/strategy") });
}

export function useStyles(enabled = true) {
  const api = useApi();
  return useQuery({ queryKey: ["styles"], queryFn: () => api<StyleOption[]>("/api/styles"), enabled });
}

// The user rewrites the strategy; the trader follows the new version from the next run.
export function useEditStrategy() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { strategy: string; note: string }) =>
      api<{ version: number }>("/api/strategy", { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["strategy"] });
      void qc.invalidateQueries({ queryKey: ["activity"] });
    },
  });
}

export function useSchedule() {
  const api = useApi();
  return useQuery({ queryKey: ["schedule"], queryFn: () => api<ScheduleResponse>("/api/schedule") });
}

export function useRuns() {
  const api = useApi();
  const activity = useActivity();
  return useQuery({
    queryKey: ["runs"],
    queryFn: () => api<Run[]>("/api/runs?limit=20"),
    refetchInterval: activity.data?.active_run ? ACTIVITY_POLL_MS : false,
    refetchIntervalInBackground: false,
  });
}

// A run is over once its status is anything but queued or running.
export function isRunOver(status: string | undefined): boolean {
  return !!status && status !== "queued" && status !== "running";
}

export const RUN_POLL_MS = 15_000;

// One run, polled every 15 s until it ends (for the Run now overlay). When it ends, the
// dashboard's data is refreshed so new trades and the new value show at once.
export function useRun(runId: string | null) {
  const api = useApi();
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["run", runId],
    enabled: !!runId,
    queryFn: async () => {
      const run = await api<Run>(`/api/runs/${encodeURIComponent(runId ?? "")}`);
      if (isRunOver(run.status)) {
        for (const key of ["activity", "runs", "portfolio", "trades", "strategy", "run-events"]) {
          void qc.invalidateQueries({ queryKey: [key] });
        }
      }
      return run;
    },
    refetchInterval: (query) => (isRunOver(query.state.data?.status) ? false : RUN_POLL_MS),
    refetchIntervalInBackground: false,
  });
}

// What each agent of a run has done so far, polled with the run while it works.
export function useRunEvents(runId: string | null, live: boolean) {
  const api = useApi();
  return useQuery({
    queryKey: ["run-events", runId],
    enabled: !!runId,
    queryFn: async () =>
      (await api<{ events?: RunEvent[] }>(`/api/runs/${encodeURIComponent(runId ?? "")}/events`)).events ?? [],
    refetchInterval: live ? RUN_POLL_MS : false,
    refetchIntervalInBackground: false,
  });
}

export function useSettings() {
  const api = useApi();
  return useQuery({ queryKey: ["settings"], queryFn: () => api<UserSettings>("/api/settings") });
}

export function useRunNow() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    // The mode applies to this run only; left out, the run uses the account's next mode.
    mutationFn: (mode?: RunMode) =>
      api<{ run_id: string; status: string }>("/api/runs", {
        method: "POST",
        ...(mode ? { body: JSON.stringify({ mode }) } : {}),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["activity"] });
      void qc.invalidateQueries({ queryKey: ["runs"] });
      void qc.invalidateQueries({ queryKey: ["portfolio"] });
    },
  });
}

export function useCancelRun() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (runId: string) => api<Run>(`/api/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" }),
    onSuccess: (run) => {
      qc.setQueryData(["run", run.run_id], run);
      for (const key of ["activity", "runs", "portfolio", "trades"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

// Deletes the user's activity log (not trades, holdings or runs).
export function useClearActivity() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api<{ cleared: boolean }>("/api/activity", { method: "DELETE" }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["activity"] });
      void qc.invalidateQueries({ queryKey: ["run-events"] });
    },
  });
}

export function useSaveSchedule() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (cfg: ScheduleConfig) =>
      api<{ config: ScheduleConfig; next_run: string | null }>("/api/schedule", {
        method: "PUT",
        body: JSON.stringify(cfg),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["schedule"] }),
  });
}

export function useDeleteSchedule() {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api("/api/schedule", { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["schedule"] }),
  });
}

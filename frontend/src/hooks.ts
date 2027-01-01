// Data hooks. Portfolio data refreshes every 30 s, only while the tab is visible
// (TanStack Query pauses interval refetches in background tabs by default), and pauses
// while a run works: the run's end refreshes it. Activity polls every 20 s, and only
// while a run is active; the Run now window polls the run and its events every 15 s.
// One tab watching a run stays near 20 requests a minute, under the API's per-user
// limit of 25 (API_REQUESTS_PER_MINUTE).

import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  useApi,
  type Activity,
  type Portfolio,
  type Run,
  type RunEvent,
  type RunMode,
  type RunTrace,
  type ScheduleConfig,
  type ScheduleResponse,
  type StrategyResponse,
  type StyleOption,
  type Trade,
  type UserSettings,
} from "./api";

export const PORTFOLIO_REFRESH_MS = 30_000;
export const ACTIVITY_POLL_MS = 20_000;

// Portfolio and trades refresh on a timer only while no run is active.
function refreshUnlessRunning(qc: QueryClient) {
  return () => (qc.getQueryData<Activity>(["activity"])?.active_run ? false : PORTFOLIO_REFRESH_MS);
}

export function usePortfolio() {
  const api = useApi();
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["portfolio"],
    queryFn: () => api<Portfolio>("/api/portfolio"),
    refetchInterval: refreshUnlessRunning(qc),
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
      // A run just ended (a scheduled one too): portfolio and trades start refreshing again, and
      // the Trace card shows the finished run.
      if (wasRunning && !activity.active_run) {
        for (const key of ["portfolio", "trades", "runs", "run-trace"]) void qc.invalidateQueries({ queryKey: [key] });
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

// The latest runs, for the Trace card's run picker. Never polled: the list refreshes when a run
// starts (Run now) or ends, so the card adds no requests while a run works.
export function useRecentRuns() {
  const api = useApi();
  return useQuery({ queryKey: ["runs", "recent"], queryFn: () => api<Run[]>("/api/runs?limit=10") });
}

// One run's trace. Fetched when picked, again when the run ends, and when the user presses Refresh.
export function useRunTrace(runId: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: ["run-trace", runId],
    enabled: !!runId,
    queryFn: () => api<RunTrace>(`/api/runs/${encodeURIComponent(runId ?? "")}/trace`),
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
        for (const key of ["activity", "runs", "portfolio", "trades", "strategy", "run-events", "run-trace"]) {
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

// Data hooks. Portfolio data refreshes every 30 s, only while the tab is visible
// (TanStack Query pauses interval refetches in background tabs by default).
// Activity polls every 3 s while a run is active and every 30 s otherwise, so a run that a
// schedule starts shows up without a page refresh.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  useApi,
  type Activity,
  type ActiveRun,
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

export const PORTFOLIO_REFRESH_MS = 30_000;
export const ACTIVITY_POLL_MS = 3_000;

export function usePortfolio() {
  const api = useApi();
  return useQuery({
    queryKey: ["portfolio"],
    queryFn: () => api<Portfolio>("/api/portfolio"),
    refetchInterval: PORTFOLIO_REFRESH_MS,
    refetchIntervalInBackground: false,
  });
}

export function useTrades(limit = 30) {
  const api = useApi();
  return useQuery({
    queryKey: ["trades", limit],
    queryFn: () => api<Trade[]>(`/api/trades?limit=${limit}`),
    refetchInterval: PORTFOLIO_REFRESH_MS,
    refetchIntervalInBackground: false,
  });
}

// How often Activity polls: fast while a run works, slowly otherwise to notice scheduled runs.
export function activityPollMs(activeRun: ActiveRun | null | undefined): number {
  return activeRun ? ACTIVITY_POLL_MS : PORTFOLIO_REFRESH_MS;
}

export function useActivity() {
  const api = useApi();
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["activity"],
    queryFn: async () => {
      const before = qc.getQueryData<Activity>(["activity"])?.active_run;
      const data = await api<Activity>("/api/activity?last_n=60");
      // A run just ended (often a scheduled one): show its trades, value and strategy at once.
      if (before && !data.active_run) {
        for (const key of ["runs", "portfolio", "trades", "strategy", "schedule"]) {
          void qc.invalidateQueries({ queryKey: [key] });
        }
      }
      return data;
    },
    refetchInterval: (query) => activityPollMs(query.state.data?.active_run),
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

export const RUN_POLL_MS = 2_000;

// One run, polled every 2 s until it ends (for the Run now overlay). When it ends, the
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

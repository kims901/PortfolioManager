import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ACTIVITY_POLL_MS, PORTFOLIO_REFRESH_MS, RUN_POLL_MS, useActivity, usePortfolio } from "../hooks";
import { jsonResponse } from "./utils";

vi.mock("@clerk/react", () => ({
  useAuth: () => ({ isLoaded: true, isSignedIn: true, getToken: async () => "token-123" }),
}));

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const RUN = { run_id: "r1", status: "running" };

describe("Polling stays under the API's per-user limit of 25 a minute", () => {
  it("one tab watching a run with the Run now window open polls about 11 times a minute", () => {
    const perMinute = (ms: number) => 60_000 / ms;
    // activity, plus the run and its events; portfolio and trades wait for the run to end
    const polled = perMinute(ACTIVITY_POLL_MS) + 2 * perMinute(RUN_POLL_MS);
    expect(polled).toBe(11);
    expect(polled + 8).toBeLessThanOrEqual(25); // one-off refreshes when a run starts or ends, a tab refocus
  });

  it("pauses portfolio refreshes while a run works and resumes when it ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let running = true;
    const fetchMock = vi.fn(async (url: string) =>
      url.startsWith("/api/activity")
        ? jsonResponse({ events: [], active_run: running ? RUN : null })
        : jsonResponse({ cash: "0" }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const portfolioCalls = () => fetchMock.mock.calls.filter(([u]) => String(u).startsWith("/api/portfolio")).length;

    const activity = renderHook(() => useActivity(), { wrapper });
    await waitFor(() => expect(activity.result.current.data?.active_run).toBeTruthy());
    renderHook(() => usePortfolio(), { wrapper });
    await waitFor(() => expect(portfolioCalls()).toBe(1));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(PORTFOLIO_REFRESH_MS * 2);
    });
    expect(portfolioCalls()).toBe(1); // no timer refresh during the run

    running = false;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ACTIVITY_POLL_MS);
    });
    await waitFor(() => expect(portfolioCalls()).toBe(2)); // the run ended: refreshed at once
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PORTFOLIO_REFRESH_MS);
    });
    await waitFor(() => expect(portfolioCalls()).toBe(3)); // and back on its timer
  });
});

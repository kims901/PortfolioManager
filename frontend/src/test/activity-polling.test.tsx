import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ACTIVITY_POLL_MS, PORTFOLIO_REFRESH_MS, activityPollMs, useActivity } from "../hooks";
import { jsonResponse } from "./utils";

vi.mock("@clerk/react", () => ({
  useAuth: () => ({ isLoaded: true, isSignedIn: true, getToken: async () => "token-123" }),
}));

afterEach(() => vi.unstubAllGlobals());

const RUN = { run_id: "r-1", status: "running", mode: "trade" };

describe("Activity polling", () => {
  it("polls fast during a run and slowly otherwise, so scheduled runs show up", () => {
    expect(activityPollMs(RUN)).toBe(ACTIVITY_POLL_MS);
    expect(activityPollMs(null)).toBe(PORTFOLIO_REFRESH_MS);
    expect(activityPollMs(undefined)).toBe(PORTFOLIO_REFRESH_MS);
  });

  it("refreshes the dashboard when a run ends", async () => {
    const replies = [
      { logs: [], active_run: RUN },
      { logs: [], active_run: null },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse(replies.shift() ?? { logs: [], active_run: null })),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["portfolio"], { cash: 1 });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useActivity(), { wrapper });
    await waitFor(() => expect(result.current.data?.active_run).toEqual(RUN));
    expect(client.getQueryState(["portfolio"])?.isInvalidated).toBe(false);

    await result.current.refetch();
    await waitFor(() => expect(result.current.data?.active_run).toBeNull());
    expect(client.getQueryState(["portfolio"])?.isInvalidated).toBe(true);
  });
});

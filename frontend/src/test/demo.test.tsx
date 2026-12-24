import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { agentActivity } from "../components/AgentFeed";
import { agentStates } from "../components/RunOverlay";
import { DEMO_LENGTH_S, demoSnapshot } from "../demo";
import { RunNowButton } from "../pages/Home";
import { jsonResponse, renderWithProviders } from "./utils";

vi.mock("@clerk/react", () => ({
  useAuth: () => ({ isLoaded: true, isSignedIn: true, getToken: async () => "token-123" }),
}));

afterEach(() => vi.unstubAllGlobals());

const T0 = Date.parse("2026-12-24T15:00:00Z");

describe("demo run", () => {
  it("moves through the three agents and finishes", () => {
    expect(agentStates(demoSnapshot(2, T0).run)).toEqual({ planner: "working", researcher: "waiting", trader: "waiting" });
    expect(agentStates(demoSnapshot(10, T0).run)).toEqual({ planner: "done", researcher: "working", trader: "waiting" });
    expect(agentStates(demoSnapshot(25, T0).run)).toEqual({ planner: "done", researcher: "done", trader: "working" });
    const end = demoSnapshot(DEMO_LENGTH_S + 1, T0);
    expect(end.run.status).toBe("succeeded");
    expect(end.run.trades).toBe(2);
    const trader = agentActivity(end.events, "trader");
    expect(trader.lines.filter((l) => l.status === "trade").map((l) => l.text)).toEqual([
      "Bought 3 AVGO @ $236.10 (demo)",
      "Sold 2 NVDA @ $188.40 (demo)",
    ]);
  });

  it("stops where it was cancelled", () => {
    const { run, events } = demoSnapshot(30, T0, 12);
    expect(run.status).toBe("cancelled");
    expect(agentStates(run).researcher).toBe("cancelled");
    expect(events.every((e) => Date.parse(e.at) <= T0 + 12_000)).toBe(true);
  });

  it("opens from the dashboard without calling the API to start a run", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
      return jsonResponse({ models: [] });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderWithProviders(<RunNowButton />);
    await userEvent.click(screen.getByRole("button", { name: "Watch a demo run" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Demo: sample data, no AWS calls, no trades");
    expect(screen.getAllByRole("listitem").length).toBeGreaterThanOrEqual(3);
    const calls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(calls.some((u) => u.startsWith("/api/runs"))).toBe(false);
  });
});

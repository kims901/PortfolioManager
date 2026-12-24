import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Run } from "../api";
import { agentStates } from "../components/RunOverlay";
import { RunNowButton } from "../pages/Home";
import { jsonResponse, renderWithProviders } from "./utils";

vi.mock("@clerk/react", () => ({
  useAuth: () => ({ isLoaded: true, isSignedIn: true, getToken: async () => "token-123" }),
}));

const base: Run = {
  run_id: "r-1",
  status: "running",
  agent: "planner",
  mode: "trade",
  trigger: "run_now",
  model: null,
  created_at: null,
  started_at: null,
  finished_at: null,
  focus: null,
  brief: null,
  appraisal: null,
  error: null,
  trades: null,
  followups: null,
  tokens: null,
  duration_s: null,
};

afterEach(() => vi.unstubAllGlobals());

describe("agent states", () => {
  it("follows the agent that is working", () => {
    expect(agentStates({ ...base, agent: "researcher" })).toEqual({
      planner: "done",
      researcher: "working",
      trader: "waiting",
    });
  });

  it("marks the agent that failed and skips the rest", () => {
    expect(agentStates({ ...base, status: "research_failed", agent: "researcher" })).toEqual({
      planner: "done",
      researcher: "failed",
      trader: "skipped",
    });
    expect(agentStates({ ...base, status: "failed", agent: "trader" }).trader).toBe("failed");
  });

  it("marks where a cancelled run stopped", () => {
    expect(agentStates({ ...base, status: "cancelled", agent: "researcher" })).toEqual({
      planner: "done",
      researcher: "cancelled",
      trader: "skipped",
    });
  });

  it("shows every agent done after a good run, and skipped after a skip", () => {
    expect(agentStates({ ...base, status: "succeeded", agent: "trader" }).trader).toBe("done");
    expect(agentStates({ ...base, status: "skipped_market_closed", agent: null }).planner).toBe("skipped");
  });
});

describe("Run now", () => {
  it("shows why a run could not start", async () => {
    const detail = "The market is closed, so the trader can't trade with live prices now.";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input) === "/api/runs" && init?.method === "POST") return jsonResponse({ detail }, 409);
        if (String(input).startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
        return jsonResponse({ models: [] });
      }),
    );
    renderWithProviders(<RunNowButton />);
    await userEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Could not start the run");
    expect(screen.getByRole("alert")).toHaveTextContent(detail);
  });

  it("says when the backend can't be reached", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input) === "/api/runs") throw new TypeError("Failed to fetch");
        if (String(input).startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
        return jsonResponse({ models: [] });
      }),
    );
    renderWithProviders(<RunNowButton />);
    await userEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Check that the backend is running");
  });

  it("shows the three agents with the one that is working", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/api/runs" && init?.method === "POST") return jsonResponse({ run_id: "r-1", status: "queued" }, 202);
        if (url === "/api/runs/r-1") return jsonResponse({ ...base, agent: "researcher", focus: { focus: "Chip makers", symbols: [], reason: "" } });
        if (url.startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
        return jsonResponse({ models: [] });
      }),
    );
    renderWithProviders(<RunNowButton />);
    await userEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByText("Researcher is working")).toBeInTheDocument();
    const cards = screen.getAllByRole("listitem");
    expect(cards.map((c) => c.getAttribute("data-state"))).toEqual(["done", "working", "waiting"]);
    expect(cards[0]).toHaveTextContent("Focus: Chip makers");
    await userEvent.click(screen.getByRole("button", { name: "Hide" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("cancels a run that is working", async () => {
    let cancelled = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/runs" && init?.method === "POST") return jsonResponse({ run_id: "r-1", status: "queued" }, 202);
      if (url === "/api/runs/r-1/cancel" && init?.method === "POST") {
        cancelled = true;
        return jsonResponse({ ...base, status: "cancelled", agent: "trader" });
      }
      if (url === "/api/runs/r-1") return jsonResponse(cancelled ? { ...base, status: "cancelled", agent: "trader" } : { ...base, agent: "trader" });
      if (url.startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
      return jsonResponse({ models: [] });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderWithProviders(<RunNowButton />);
    await userEvent.click(screen.getByRole("button", { name: "Run now" }));
    await userEvent.click(await screen.findByRole("button", { name: "Cancel run" }));
    expect(await screen.findByText("Run cancelled")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem").map((c) => c.getAttribute("data-state"))).toEqual(["done", "done", "cancelled"]);
    expect(screen.queryByRole("button", { name: "Cancel run" })).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.some((c) => String(c[0]) === "/api/runs/r-1/cancel")).toBe(true);
  });
});

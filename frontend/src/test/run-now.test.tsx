import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Run, RunEvent } from "../api";
import { agentActivity, toolLabel } from "../components/AgentFeed";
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
  it("opens the window without starting a run, and Start run starts it once", async () => {
    let posts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/api/runs" && init?.method === "POST") {
          posts += 1;
          return jsonResponse({ run_id: "r-1", status: "queued" }, 202);
        }
        if (url === "/api/runs/r-1") return jsonResponse({ ...base, status: "queued", agent: null });
        if (url.startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
        return jsonResponse({ models: [] });
      }),
    );
    renderWithProviders(<RunNowButton />);
    await userEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByText("Ready to start a run")).toBeInTheDocument();
    expect(posts).toBe(0);
    const start = screen.getByRole("button", { name: "Start run" });
    await userEvent.click(start);
    expect(await screen.findByRole("button", { name: "Run started" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Run started" }));
    expect(posts).toBe(1);
  });

  it("picks the next mode, and a switch changes it for this run", async () => {
    const bodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/api/runs" && init?.method === "POST") {
          bodies.push(init.body ? JSON.parse(String(init.body)) : null);
          return jsonResponse({ run_id: "r-1", status: "queued" }, 202);
        }
        if (url === "/api/portfolio") return jsonResponse({ next_mode: "rebalance" });
        if (url === "/api/runs/r-1") return jsonResponse({ ...base, status: "queued", agent: null });
        if (url.startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
        return jsonResponse({ models: [] });
      }),
    );
    renderWithProviders(<RunNowButton />);
    await userEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByRole("radio", { name: /Rebalance/ })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("radio", { name: /Trade/ })).toHaveAttribute("aria-checked", "false");
    await userEvent.click(screen.getByRole("radio", { name: /Trade/ }));
    expect(screen.getByRole("radio", { name: /Trade/ })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText(/for this run only/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start run" }));
    await screen.findByRole("button", { name: "Run started" });
    expect(bodies).toEqual([{ mode: "trade" }]);
    expect(screen.queryByRole("radiogroup")).not.toBeInTheDocument(); // the switch goes once the run starts
  });

  it("says a closed-market run uses the latest prices, and still lets it start", async () => {
    const bodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/api/runs" && init?.method === "POST") {
          bodies.push(init.body ? JSON.parse(String(init.body)) : null);
          return jsonResponse({ run_id: "r-closed", status: "queued" }, 202);
        }
        if (url === "/api/portfolio")
          return jsonResponse({ market: { source: "massive", is_market_open: false, run_now_when_closed: true } });
        if (url === "/api/runs/r-closed") return jsonResponse({ ...base, run_id: "r-closed", status: "queued", agent: null });
        if (url.startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
        return jsonResponse({ models: [] });
      }),
    );
    renderWithProviders(<RunNowButton />);
    await userEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByText(/market is closed, so this run uses the latest prices/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start run" }));
    await screen.findByRole("button", { name: "Run started" });
    expect(bodies).toHaveLength(1);
    expect(screen.queryByText(/market is closed, so this run uses/)).not.toBeInTheDocument();
  });

  it("shows why a run could not start", async () => {
    const detail = "A run is already in progress";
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
    await userEvent.click(await screen.findByRole("button", { name: "Start run" }));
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
    await userEvent.click(await screen.findByRole("button", { name: "Start run" }));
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
    await userEvent.click(await screen.findByRole("button", { name: "Start run" }));
    expect(await screen.findByText("Researcher is working")).toBeInTheDocument();
    const cards = screen.getAllByRole("listitem");
    expect(cards.map((c) => c.getAttribute("data-state"))).toEqual(["done", "working", "waiting"]);
    expect(cards[0]).toHaveTextContent("Focus: Chip makers");
    expect(cards.map((c) => c.querySelector("svg.agent-art")?.getAttribute("data-agent"))).toEqual([
      "planner",
      "researcher",
      "trader",
    ]);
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
    await userEvent.click(await screen.findByRole("button", { name: "Start run" }));
    await userEvent.click(await screen.findByRole("button", { name: "Cancel run" }));
    expect(await screen.findByText("Run cancelled")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem").map((c) => c.getAttribute("data-state"))).toEqual(["done", "done", "cancelled"]);
    expect(screen.queryByRole("button", { name: "Cancel run" })).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.some((c) => String(c[0]) === "/api/runs/r-1/cancel")).toBe(true);
  });

  it("shows what each agent is doing", async () => {
    const ev = (at: string, agent: RunEvent["agent"], kind: string, extra: Partial<RunEvent> = {}): RunEvent => ({
      at: `2026-12-24T15:00:${at}.000000Z`,
      agent,
      kind,
      tool: null,
      phase: null,
      message: "",
      ...extra,
    });
    const events: RunEvent[] = [
      ev("00", "planner", "trace", { message: "Run started (trade)" }),
      ev("04", "planner", "trace", { message: "Chose what to research" }),
      ev("05", "researcher", "trace", { message: "Started: research-initial" }),
      ev("06", "researcher", "function", { tool: "tavily_search", phase: "start" }),
      ev("09", "researcher", "function", { tool: "tavily_search", phase: "end" }),
      ev("10", "researcher", "function", { tool: "fetch", phase: "start" }),
      ev("12", "researcher", "generation", { phase: "start" }),
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/api/runs" && init?.method === "POST") return jsonResponse({ run_id: "r-1", status: "queued" }, 202);
        if (url === "/api/runs/r-1/events") return jsonResponse({ events });
        if (url === "/api/runs/r-1") return jsonResponse({ ...base, agent: "researcher" });
        if (url.startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
        return jsonResponse({ models: [] });
      }),
    );
    renderWithProviders(<RunNowButton />);
    await userEvent.click(screen.getByRole("button", { name: "Run now" }));
    await userEvent.click(await screen.findByRole("button", { name: "Start run" }));
    expect(await screen.findByText("Searching the web")).toBeInTheDocument();
    expect(screen.getByText("Reading a web page")).toBeInTheDocument();
    expect(screen.getByText("Thinking")).toBeInTheDocument();
    expect(screen.getByText("Chose what to research")).toBeInTheDocument();
  });
});

describe("agent activity", () => {
  it("turns events into plain lines and counts", () => {
    const a = agentActivity(
      [
        { at: "2026-12-24T15:00:00Z", agent: "trader", kind: "function", tool: "buy_shares", phase: "start", message: "" },
        { at: "2026-12-24T15:00:02Z", agent: "trader", kind: "account", tool: null, phase: null, message: "Bought 3 AAPL @ $100" },
        { at: "2026-12-24T15:00:02Z", agent: "trader", kind: "function", tool: "buy_shares", phase: "end", message: "Ended function buy_shares" },
        { at: "2026-12-24T15:00:03Z", agent: "researcher", kind: "function", tool: "fetch", phase: "start", message: "" },
      ],
      "trader",
    );
    expect(a.lines.map((l) => [l.text, l.status])).toEqual([
      ["Placing a buy order", "done"],
      ["Bought 3 AAPL @ $100", "trade"],
    ]);
    expect(a.tools).toBe(1);
    expect(toolLabel("get_aggs")).toBe("Using get aggs");
  });
});

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { RunTrace, TraceSpan } from "../api";
import { TraceCard } from "../components/TraceCard";
import { duration } from "../format";
import { jsonResponse, renderWithProviders } from "./utils";

vi.mock("@clerk/react", () => ({
  useAuth: () => ({ isLoaded: true, isSignedIn: true, getToken: async () => "token-123" }),
}));

afterEach(() => vi.unstubAllGlobals());

const span = (id: string, parent: string | null, depth: number, kind: TraceSpan["kind"], name: string, start: number, ms: number | null, extra: Partial<TraceSpan> = {}): TraceSpan => ({
  id,
  parent_id: parent,
  depth,
  kind,
  name,
  model: null,
  server: null,
  tokens: null,
  error: false,
  start_ms: start,
  duration_ms: ms,
  ...extra,
});

const TRACE: RunTrace = {
  run_id: "r-20270101T100000Z-abcd",
  status: "succeeded",
  active: false,
  spans: [
    span("a", null, 0, "run", "Planner run", 0, 100_000),
    span("b", "a", 1, "lambda", "Researcher Lambda", 1_000, 40_000),
    span("c", "b", 2, "step", "Initial research", 1_500, 39_000),
    span("d", "c", 3, "agent", "Researcher", 2_000, 38_000),
    span("e", "d", 4, "llm", "gpt-oss-120b", 3_000, 2_500, { model: "openai.gpt-oss-120b-1:0", tokens: 1200 }),
    span("f", "d", 4, "tool", "tavily_search", 6_000, 1_000, { server: "tavily" }),
    span("g", "a", 1, "lambda", "Trader Lambda", 42_000, 58_000, { error: true }),
  ],
  summary: {
    duration_ms: 100_000,
    agents: { count: 1, names: ["Researcher"] },
    lambdas: { count: 2, names: ["Researcher Lambda", "Trader Lambda"] },
    llm_calls: { count: 1, names: ["gpt-oss-120b"] },
    tool_calls: { count: 1, names: ["tavily_search"] },
    tokens: 1200,
    errors: 1,
  },
};

const RUNS = [
  { run_id: "r-skipped", status: "skipped_market_closed", mode: null, started_at: null, created_at: "2027-01-01T11:00:00Z" },
  { run_id: TRACE.run_id, status: "succeeded", mode: "trade", started_at: "2027-01-01T10:00:00Z", created_at: null },
];

function mockApi(trace: RunTrace = TRACE) {
  const fetchMock = vi.fn(async (url: string) => (url.startsWith("/api/runs?") ? jsonResponse(RUNS) : jsonResponse(trace)));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("Trace card", () => {
  it("shows the latest run that reached the agents, with its counts", async () => {
    const fetchMock = mockApi();
    renderWithProviders(<TraceCard />);
    expect(await screen.findByText("Planner run")).toBeInTheDocument();
    const urls = fetchMock.mock.calls.map(([u]) => String(u));
    expect(urls).toContain(`/api/runs/${TRACE.run_id}/trace`); // the skipped run is not the default
    expect(screen.getAllByText("100.0 s")).toHaveLength(2); // the whole trace and the run row (under 2 minutes)
    expect(screen.getByText("Lambda calls").closest(".trace-tile")).toHaveTextContent("2Lambda calls");
    expect(screen.getByText("LLM calls").closest(".trace-tile")).toHaveTextContent("gpt-oss-120b");
    expect(screen.getByText("1 span failed")).toBeInTheDocument();
    expect(screen.getByText("1,200 tokens")).toBeInTheDocument();
  });

  it("starts with each agent's calls folded, and Expand all and Collapse all work", async () => {
    mockApi();
    renderWithProviders(<TraceCard />);
    await screen.findByText("Researcher", { selector: ".trace-name" });
    expect(screen.queryByText("tavily_search", { selector: ".trace-name" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Expand Researcher" }));
    expect(screen.getByText("tavily_search", { selector: ".trace-name" })).toBeInTheDocument();
    expect(screen.getByText("tavily")).toBeInTheDocument(); // the tool's MCP server
    await userEvent.click(screen.getByRole("button", { name: "Collapse all" }));
    expect(screen.queryByText("Researcher Lambda")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Expand all" }));
    const tree = screen.getByRole("list", { name: "Trace spans" });
    expect(within(tree).getByText("gpt-oss-120b")).toBeInTheDocument();
  });

  it("asks for a trace only when a run is picked, never on a timer", async () => {
    const fetchMock = mockApi({ ...TRACE, active: true, status: "running" });
    renderWithProviders(<TraceCard />);
    await screen.findByText("In progress");
    const traceCalls = () => fetchMock.mock.calls.filter(([u]) => String(u).endsWith("/trace")).length;
    expect(traceCalls()).toBe(1);
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(traceCalls()).toBe(2));
    await userEvent.selectOptions(screen.getByRole("combobox"), "r-skipped");
    await waitFor(() => expect(traceCalls()).toBe(3));
  });

  it("explains an empty trace", async () => {
    mockApi({ ...TRACE, spans: [], summary: null });
    renderWithProviders(<TraceCard />);
    expect(await screen.findByText(/This run has no trace/)).toBeInTheDocument();
  });
});

describe("duration", () => {
  it("reads like the trace views elsewhere", () => {
    expect(duration(850)).toBe("850 ms");
    expect(duration(12_400)).toBe("12.4 s");
    expect(duration(208_000)).toBe("3m 28s");
  });
});

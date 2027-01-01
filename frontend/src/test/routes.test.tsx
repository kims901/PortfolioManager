import { screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { jsonResponse, renderWithProviders } from "./utils";

const auth = { isLoaded: true, isSignedIn: false, getToken: vi.fn(async () => "token-123") };

vi.mock("@clerk/react", () => ({
  useAuth: () => auth,
  useClerk: () => ({ signOut: vi.fn() }),
  SignIn: () => <div>Clerk sign in</div>,
  SignUp: () => <div>Clerk sign up</div>,
  UserButton: () => <div>user</div>,
}));

const portfolio = {
  onboarded: true, style: "patience", model: "amazon.nova-2-lite", model_label: "Amazon Nova 2 Lite", researcher_model: "deepseek.v3.2",
  researcher_model_label: "DeepSeek V3.2", cash: 9000,
  portfolio_value: 10250, pnl: 250, total_return_pct: 2.5,
  holdings: [{ symbol: "AAPL", quantity: 5, price: 250, avg_cost: 200, cost: 1000, market_value: 1250, unrealized_pnl: 250 }],
  prices_unavailable: [], time_series: [{ t: "2026-12-22T15:00:00Z", value: 10000 }], strategy: "Buy quality.",
  strategy_version: 2, latest_appraisal: "Holding steady.", next_mode: "rebalance",
  market: { source: "simulator", is_market_open: true }, active_run: null,
};
const trades = [{ trade_id: "t1", symbol: "AAPL", side: "buy", quantity: 5, price: 200.4, total: 1002, realized_pnl: 0,
  rationale: "Strong services growth.", timestamp: "2026-12-22T15:00:00Z", run_id: "r1" }];

function mockApi(onboarded = true) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
    const url = String(input);
    void _init;
    if (url.startsWith("/api/me")) return jsonResponse({ created: false, onboarded, style: onboarded ? "patience" : null });
    if (url.startsWith("/api/styles")) return jsonResponse([{ id: "patience", label: "Patience", summary: "Value" }]);
    if (url.startsWith("/api/portfolio")) return jsonResponse(portfolio);
    if (url.startsWith("/api/trades")) return jsonResponse(trades);
    if (url.startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
    if (url.startsWith("/api/runs?")) return jsonResponse([]); // the Trace card's run picker
    return jsonResponse({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("route guards", () => {
  beforeEach(() => {
    auth.isSignedIn = false;
    vi.unstubAllGlobals();
  });

  it("sends logged-out users from /home to /login", async () => {
    mockApi();
    renderWithProviders(<AppRoutes />, "/home");
    expect(await screen.findByText("Clerk sign in")).toBeInTheDocument();
  });

  it("shows the landing page to logged-out users", async () => {
    renderWithProviders(<AppRoutes />, "/");
    expect(await screen.findByText(/simulated/i, { selector: "strong" })).toBeInTheDocument();
    expect(screen.getAllByText(/financial advice/i).length).toBeGreaterThan(0);
  });

  it("sends logged-in users from /login to /home", async () => {
    auth.isSignedIn = true;
    mockApi();
    renderWithProviders(<AppRoutes />, "/login");
    expect(await screen.findByText("Your AI trader")).toBeInTheDocument();
  });

  it("asks a new user to pick a starting style first", async () => {
    auth.isSignedIn = true;
    mockApi(false);
    renderWithProviders(<AppRoutes />, "/home");
    expect(await screen.findByText("Pick a starting style")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /Patience/ })).toBeInTheDocument();
  });
});

describe("dashboard", () => {
  it("shows value, profit, holdings, strategy, appraisal and trades with rationale", async () => {
    auth.isSignedIn = true;
    const fetchMock = mockApi();
    renderWithProviders(<AppRoutes />, "/home");
    expect(await screen.findByText("$10,250")).toBeInTheDocument();
    expect(screen.getByText("+$250")).toBeInTheDocument();
    expect(screen.getByText("+2.50%")).toBeInTheDocument();
    expect(screen.getByText("Amazon Nova 2 Lite")).toBeInTheDocument();
    expect(screen.getByText("Buy quality.")).toBeInTheDocument();
    expect(screen.getByText("Holding steady.")).toBeInTheDocument();
    expect(await screen.findByText("Strong services growth.")).toBeInTheDocument();
    expect(screen.getByLabelText("Holdings by value")).toHaveTextContent("AAPL");
    expect(screen.getByRole("button", { name: "Run now" })).toBeEnabled();
    await waitFor(() => {
      const authHeaders = fetchMock.mock.calls.map((c) => new Headers(c[1]?.headers).get("Authorization"));
      expect(authHeaders.every((h) => h === "Bearer token-123")).toBe(true);
    });
  });
});

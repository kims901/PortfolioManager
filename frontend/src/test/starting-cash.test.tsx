import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { parseStartingCash, StylePicker } from "../pages/StylePicker";
import { jsonResponse, renderWithProviders } from "./utils";

vi.mock("@clerk/react", () => ({
  useAuth: () => ({ isLoaded: true, isSignedIn: true, getToken: async () => "token-123" }),
  UserButton: () => null,
  SignOutButton: () => null,
}));

afterEach(() => vi.unstubAllGlobals());

const STYLES = [{ id: "bold", label: "Bold", summary: "Takes risks" }];

function api() {
  return vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/styles") return jsonResponse(STYLES);
    if (init?.method === "POST") return jsonResponse({ onboarded: true });
    return jsonResponse({});
  });
}

describe("starting amount", () => {
  it("parses whole dollars within the limits", () => {
    expect(parseStartingCash("25,000")).toBe(25000);
    expect(parseStartingCash("$1,000,000")).toBe(1000000);
    expect(parseStartingCash("999")).toMatch(/between \$1,000 and \$1,000,000/);
    expect(parseStartingCash("12.50")).toMatch(/whole dollar/);
    expect(parseStartingCash("")).toMatch(/whole dollar/);
  });

  it("sends the chosen amount with the style, and $25,000 by default", async () => {
    const fetchMock = api();
    vi.stubGlobal("fetch", fetchMock);
    renderWithProviders(<StylePicker />);
    await userEvent.click(await screen.findByRole("button", { name: /Bold/ }));
    const amount = screen.getByLabelText("Starting amount (simulated dollars)");
    expect(amount).toHaveValue("25,000");
    await userEvent.clear(amount);
    await userEvent.type(amount, "50000");
    await userEvent.click(screen.getByRole("button", { name: "Start trading (simulated)" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([, i]) => i?.method === "POST")).toBe(true));
    const [, init] = fetchMock.mock.calls.find(([, i]) => i?.method === "POST") as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({ style: "bold", starting_cash: 50000 });
  });

  it("explains an amount out of range and sends nothing", async () => {
    const fetchMock = api();
    vi.stubGlobal("fetch", fetchMock);
    renderWithProviders(<StylePicker />);
    await userEvent.click(await screen.findByRole("button", { name: /Bold/ }));
    const amount = screen.getByLabelText("Starting amount (simulated dollars)");
    await userEvent.clear(amount);
    await userEvent.type(amount, "500");
    await userEvent.click(screen.getByRole("button", { name: "Start trading (simulated)" }));
    expect(screen.getByRole("alert")).toHaveTextContent("between $1,000 and $1,000,000");
    expect(fetchMock.mock.calls.some(([, i]) => i?.method === "POST")).toBe(false);
  });
});

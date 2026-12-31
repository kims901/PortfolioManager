import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { PREMIUM_NOTE } from "../pages/Schedule";
import { applyTheme } from "../theme";
import { jsonResponse, renderWithProviders } from "./utils";

const auth = { isLoaded: true, isSignedIn: false, getToken: vi.fn(async () => "token-123") };

vi.mock("@clerk/react", () => ({
  useAuth: () => auth,
  useClerk: () => ({ signOut: vi.fn() }),
  SignIn: () => <div>Clerk sign in</div>,
  SignUp: () => <div>Clerk sign up</div>,
  UserButton: () => <div>user</div>,
}));

function schedule(isPremium: boolean) {
  return {
    config: null, is_premium: isPremium, models: [], next_run: null, presets: [], default_minutes: 60,
    min_minutes: 15, runs_today: 0, daily_cap: 10,
  };
}

function mockApi({ onboarded = true, premium = false } = {}) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/me")) return jsonResponse({ created: false, onboarded, style: onboarded ? "patience" : null });
      if (url.startsWith("/api/styles")) return jsonResponse([{ id: "patience", label: "Patience", summary: "Value" }]);
      if (url.startsWith("/api/schedule")) return jsonResponse(schedule(premium));
      if (url.startsWith("/api/runs")) return jsonResponse([]);
      if (url.startsWith("/api/activity")) return jsonResponse({ logs: [], active_run: null });
      return jsonResponse({}, 404);
    }),
  );
}

describe("theme toggle on public and onboarding pages", () => {
  beforeEach(() => {
    auth.isSignedIn = false;
    vi.unstubAllGlobals();
    localStorage.clear();
    applyTheme("dark");
  });

  it.each([
    ["landing", "/"],
    ["sign in", "/login"],
    ["sign up", "/signup"],
  ])("shows the toggle on the %s page and switches the theme", async (_name, path) => {
    renderWithProviders(<AppRoutes />, path);
    const toggle = await screen.findByRole("button", { name: "Switch between light and dark theme" });
    await userEvent.click(toggle);
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(localStorage.getItem("portfolio-manager-theme")).toBe("light");
  });

  it("shows the toggle on the starting style page", async () => {
    auth.isSignedIn = true;
    mockApi({ onboarded: false });
    renderWithProviders(<AppRoutes />, "/home");
    expect(await screen.findByText("Pick a starting style")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Switch between light and dark theme" })).toBeInTheDocument();
  });
});

describe("Premium note on the Schedule page", () => {
  beforeEach(() => {
    auth.isSignedIn = true;
    vi.unstubAllGlobals();
  });

  it("sits right under the Schedule title for a standard user", async () => {
    mockApi({ premium: false });
    renderWithProviders(<AppRoutes />, "/schedule");
    const title = await screen.findByRole("heading", { level: 1, name: "Schedule" });
    const note = title.nextElementSibling;
    expect(note).toHaveTextContent(PREMIUM_NOTE);
    expect(note).toHaveClass("premium-note");
    expect(screen.getAllByText(PREMIUM_NOTE)).toHaveLength(1);
  });

  it("is hidden for a Premium user", async () => {
    mockApi({ premium: true });
    renderWithProviders(<AppRoutes />, "/schedule");
    await screen.findByRole("heading", { level: 1, name: "Schedule" });
    expect(screen.queryByText(PREMIUM_NOTE)).not.toBeInTheDocument();
  });
});

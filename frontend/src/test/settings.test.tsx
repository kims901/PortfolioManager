import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { Settings } from "../pages/Settings";
import { jsonResponse, renderWithProviders } from "./utils";

vi.mock("@clerk/react", () => ({
  useAuth: () => ({
    isLoaded: true,
    isSignedIn: true,
    getToken: async () => "token-123",
  }),
  useClerk: () => ({ signOut: vi.fn() }),
}));

const settings = {
  use_many_models: true,
  trader_model: "gpt-5.4-mini",
  researcher_model: "gpt-5.4-mini",
  models: [
    { id: "gpt-5.4-mini", label: "GPT 5.4 mini" },
    { id: "gpt-5.5", label: "GPT 5.5" },
    { id: "grok-4.3", label: "Grok 4.3" },
  ],
  pushover_configured: false,
  push_available: true,
};

describe("settings models", () => {
  it("saves the trader and researcher models separately", async () => {
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input).startsWith("/api/settings") && init?.method === "PUT")
          return jsonResponse({ saved: [] });
        return jsonResponse(settings);
      },
    );
    vi.stubGlobal("fetch", fetchMock);
    renderWithProviders(<Settings />, "/settings");

    await userEvent.selectOptions(
      await screen.findByLabelText("Trader model"),
      "gpt-5.5",
    );
    await userEvent.selectOptions(
      screen.getByLabelText("Researcher model"),
      "grok-4.3",
    );

    await waitFor(() => {
      const bodies = fetchMock.mock.calls
        .filter((c) => c[1]?.method === "PUT")
        .map((c) => JSON.parse(String(c[1]?.body)));
      expect(bodies).toContainEqual({ trader_model: "gpt-5.5" });
      expect(bodies).toContainEqual({ researcher_model: "grok-4.3" });
    });
    vi.unstubAllGlobals();
  });

  it("shows both dropdowns disabled when the app allows one model", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({
          ...settings,
          use_many_models: false,
          models: settings.models.slice(0, 1),
        }),
      ),
    );
    renderWithProviders(<Settings />, "/settings");
    expect(await screen.findByLabelText("Trader model")).toBeDisabled();
    expect(screen.getByLabelText("Researcher model")).toBeDisabled();
    vi.unstubAllGlobals();
  });
});

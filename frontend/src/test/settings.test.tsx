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
  planner_model: "amazon.nova-2-lite",
  trader_model: "amazon.nova-2-lite",
  researcher_model: "amazon.nova-2-lite",
  models: [
    { id: "amazon.nova-2-lite", label: "Amazon Nova 2 Lite", provider: "Amazon" },
    { id: "amazon.nova-pro", label: "Amazon Nova Pro", provider: "Amazon" },
    { id: "openai.gpt-5.5", label: "OpenAI GPT-5.5", provider: "OpenAI" },
    { id: "deepseek.v3.2", label: "DeepSeek V3.2", provider: "DeepSeek" },
  ],
  pushover_configured: false,
  push_available: true,
};

describe("settings models", () => {
  it("saves the planner model", async () => {
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input).startsWith("/api/settings") && init?.method === "PUT")
          return jsonResponse({ saved: ["planner_model"] });
        return jsonResponse(settings);
      },
    );
    vi.stubGlobal("fetch", fetchMock);
    renderWithProviders(<Settings />, "/settings");

    const select = await screen.findByLabelText("Planner model");
    expect(select).toHaveValue("amazon.nova-2-lite");
    await userEvent.selectOptions(select, "openai.gpt-5.5");

    await waitFor(() => {
      const bodies = fetchMock.mock.calls
        .filter((c) => c[1]?.method === "PUT")
        .map((c) => JSON.parse(String(c[1]?.body)));
      expect(bodies).toContainEqual({ planner_model: "openai.gpt-5.5" });
    });
    vi.unstubAllGlobals();
  });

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
      "openai.gpt-5.5",
    );
    await userEvent.selectOptions(
      screen.getByLabelText("Researcher model"),
      "deepseek.v3.2",
    );

    await waitFor(() => {
      const bodies = fetchMock.mock.calls
        .filter((c) => c[1]?.method === "PUT")
        .map((c) => JSON.parse(String(c[1]?.body)));
      expect(bodies).toContainEqual({ trader_model: "openai.gpt-5.5" });
      expect(bodies).toContainEqual({ researcher_model: "deepseek.v3.2" });
    });
    vi.unstubAllGlobals();
  });

  it("groups the models by provider, Amazon first", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(settings)));
    renderWithProviders(<Settings />, "/settings");
    const select = await screen.findByLabelText("Trader model");
    const groups = Array.from(select.querySelectorAll("optgroup")).map((g) => g.label);
    expect(groups).toEqual(["Amazon", "OpenAI", "DeepSeek"]);
    expect(select).toHaveValue("amazon.nova-2-lite");
    vi.unstubAllGlobals();
  });

  it("shows every dropdown disabled when the app allows one model", async () => {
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
    expect(await screen.findByLabelText("Planner model")).toBeDisabled();
    expect(screen.getByLabelText("Trader model")).toBeDisabled();
    expect(screen.getByLabelText("Researcher model")).toBeDisabled();
    vi.unstubAllGlobals();
  });
});

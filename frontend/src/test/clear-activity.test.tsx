import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ClearActivity } from "../pages/Home";
import { jsonResponse, renderWithProviders } from "./utils";

vi.mock("@clerk/react", () => ({
  useAuth: () => ({ isLoaded: true, isSignedIn: true, getToken: async () => "token-123" }),
}));

afterEach(() => vi.unstubAllGlobals());

describe("Clear activity", () => {
  it("asks first, and Keep deletes nothing", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ cleared: true }));
    vi.stubGlobal("fetch", fetchMock);
    renderWithProviders(<ClearActivity />);
    await userEvent.click(screen.getByRole("button", { name: "Clear activity" }));
    expect(screen.getByText("Delete all activity? This can't be undone.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Clear activity" })).toBeInTheDocument();
  });

  it("deletes the activity log after the confirm", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ cleared: true }));
    vi.stubGlobal("fetch", fetchMock);
    renderWithProviders(<ClearActivity />);
    await userEvent.click(screen.getByRole("button", { name: "Clear activity" }));
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/activity");
    expect(init.method).toBe("DELETE");
    expect(await screen.findByRole("button", { name: "Clear activity" })).toBeInTheDocument();
  });

  it("shows why it could not clear", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ detail: "Wait for the current run to finish" }, 409)));
    renderWithProviders(<ClearActivity />);
    await userEvent.click(screen.getByRole("button", { name: "Clear activity" }));
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wait for the current run to finish");
  });
});

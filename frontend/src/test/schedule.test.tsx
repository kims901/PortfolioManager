import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Preset } from "../api";
import { ScheduleForm, validateSchedule } from "../pages/Schedule";
import { renderWithProviders } from "./utils";

const presets: Preset[] = [
  { id: "every_15", label: "Every 15 minutes", kind: "interval", minutes: 15 },
  { id: "every_60", label: "Every hour", kind: "interval", minutes: 60 },
  { id: "market_hourly", label: "Hourly on weekdays", kind: "cron", cron: "0 10-15 ? * MON-FRI *" },
  { id: "daily_open", label: "Once a day at 9:45 on weekdays", kind: "cron", cron: "45 9 ? * MON-FRI *" },
];

describe("schedule form", () => {
  it("defaults to once a day in New York time and saves", async () => {
    const onSave = vi.fn();
    renderWithProviders(<ScheduleForm initial={null} presets={presets} defaultMinutes={60} onSave={onSave} isPremium />);
    await userEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    expect(onSave).toHaveBeenCalledWith({
      enabled: true,
      kind: "cron",
      minutes: null,
      cron: "45 9 ? * MON-FRI *",
      timezone: "America/New_York",
    });
  });

  it("saves the planner, trader and researcher models for scheduled runs", async () => {
    const onSave = vi.fn();
    const models = [
      { id: "amazon.nova-2-lite", label: "Amazon Nova 2 Lite", provider: "Amazon" },
      { id: "deepseek.v3.2", label: "DeepSeek V3.2", provider: "DeepSeek" },
    ];
    renderWithProviders(
      <ScheduleForm
        initial={null}
        presets={presets}
        defaultMinutes={60}
        onSave={onSave}
        models={models}
        plannerModel="amazon.nova-2-lite"
        traderModel="amazon.nova-2-lite"
        researcherModel="amazon.nova-2-lite"
        isPremium
      />,
    );
    await userEvent.selectOptions(screen.getByLabelText("Planner model for scheduled runs"), "deepseek.v3.2");
    await userEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({
        planner_model: "deepseek.v3.2",
        trader_model: "amazon.nova-2-lite",
        researcher_model: "amazon.nova-2-lite",
      }),
    );
  });

  it("falls back to the first preset when the daily one is missing", async () => {
    const onSave = vi.fn();
    renderWithProviders(<ScheduleForm initial={null} presets={presets.slice(1, 2)} defaultMinutes={60} onSave={onSave} isPremium />);
    await userEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ kind: "interval", minutes: 60 }));
  });

  it("rejects intervals under 15 minutes", async () => {
    const onSave = vi.fn();
    renderWithProviders(<ScheduleForm initial={null} presets={presets} defaultMinutes={60} onSave={onSave} isPremium />);
    await userEvent.selectOptions(screen.getByLabelText("How often"), "custom");
    const minutes = screen.getByLabelText("Minutes between runs");
    fireEvent.change(minutes, { target: { value: "10" } });
    await userEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    expect(screen.getByRole("alert")).toHaveTextContent("at least 15 minutes");
    expect(onSave).not.toHaveBeenCalled();
  });

  it("accepts an advanced cron with a time zone and can pause", async () => {
    const onSave = vi.fn();
    renderWithProviders(<ScheduleForm initial={null} presets={presets} defaultMinutes={60} onSave={onSave} isPremium />);
    await userEvent.click(screen.getByLabelText(/Schedule is on/));
    await userEvent.selectOptions(screen.getByLabelText("How often"), "advanced");
    const cron = screen.getByLabelText(/Cron expression/);
    await userEvent.clear(cron);
    await userEvent.type(cron, "30 9 ? * MON-FRI *");
    await userEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ enabled: false, kind: "cron", cron: "30 9 ? * MON-FRI *" }));
  });

  it("keeps Save enabled for a standard user and says scheduling is for Premium", async () => {
    const onSave = vi.fn();
    renderWithProviders(<ScheduleForm initial={null} presets={presets} defaultMinutes={60} onSave={onSave} />);
    const save = screen.getByRole("button", { name: "Save schedule" });
    expect(save).toBeEnabled();
    await userEvent.click(save);
    expect(screen.getByRole("alert")).toHaveTextContent("Only Premium clients can set the schedule.");
    expect(onSave).not.toHaveBeenCalled();
  });

  it("validates cron shape", () => {
    expect(validateSchedule({ enabled: true, kind: "cron", minutes: null, cron: "0 9 * *", timezone: "UTC" })).toMatch(/6 fields/);
    expect(validateSchedule({ enabled: true, kind: "cron", minutes: null, cron: "0 9 * * * *", timezone: "UTC" })).toMatch(/\?/);
  });
});

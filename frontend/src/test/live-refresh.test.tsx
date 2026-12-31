import { afterEach, describe, expect, it } from "vitest";
import type { Portfolio } from "../api";
import { chartData } from "../components/PortfolioChart";
import {
  MARKET_CLOSED_REFRESH_MS,
  PORTFOLIO_REFRESH_MS,
  liveValues,
  portfolioRefreshMs,
  recordLiveValue,
  resetLiveValues,
} from "../hooks";

function portfolio(overrides: Partial<Portfolio> = {}): Portfolio {
  return {
    onboarded: true,
    style: "patience",
    model: "m",
    model_label: "M",
    researcher_model: "m",
    researcher_model_label: "M",
    cash: 336,
    portfolio_value: 24_951,
    starting_cash: 25_000,
    pnl: -49,
    total_return_pct: -0.2,
    holdings: [],
    prices_unavailable: [],
    time_series: [
      { t: "2026-12-31T14:00:00Z", value: 25_000 },
      { t: "2026-12-31T15:00:00Z", value: 24_951 },
    ],
    strategy: "",
    strategy_version: 1,
    latest_appraisal: "",
    next_mode: "trade",
    market: { source: "massive", is_market_open: true },
    active_run: null,
    refresh_seconds: 30,
    ...overrides,
  };
}

afterEach(() => resetLiveValues());

describe("Dashboard refresh interval", () => {
  it("uses the API's interval while the market is open", () => {
    expect(portfolioRefreshMs(portfolio({ refresh_seconds: 15 }), false)).toBe(15_000);
    expect(portfolioRefreshMs(portfolio({ refresh_seconds: undefined }), false)).toBe(PORTFOLIO_REFRESH_MS);
    expect(portfolioRefreshMs(undefined, false)).toBe(PORTFOLIO_REFRESH_MS);
  });

  it("slows down while the market is closed and stops during a run", () => {
    expect(portfolioRefreshMs(portfolio({ market: { source: "massive", is_market_open: false } }), false)).toBe(
      MARKET_CLOSED_REFRESH_MS,
    );
    expect(portfolioRefreshMs(portfolio(), true)).toBe(false);
    expect(portfolioRefreshMs(portfolio({ active_run: { run_id: "r1", status: "running" } }), false)).toBe(
      false,
    );
  });
});

describe("Live chart points", () => {
  it("adds a point per refresh after the last saved one, without changing the saved series", () => {
    const p = portfolio();
    recordLiveValue(p, new Date("2026-12-31T15:00:30Z"));
    recordLiveValue({ ...p, portfolio_value: 24_970 }, new Date("2026-12-31T15:01:00Z"));
    expect(liveValues(p)).toEqual([
      { t: "2026-12-31T15:00:30.000Z", value: 24_951 },
      { t: "2026-12-31T15:01:00.000Z", value: 24_970 },
    ]);
    expect(p.time_series).toHaveLength(2);
  });

  it("drops live points once a newer saved point exists", () => {
    const p = portfolio();
    recordLiveValue(p, new Date("2026-12-31T15:00:30Z"));
    const afterRun = portfolio({
      time_series: [...p.time_series, { t: "2026-12-31T15:05:00Z", value: 24_990 }],
    });
    expect(liveValues(afterRun)).toEqual([]);
  });

  it("skips refreshes during a run, with a missing price or while the market is closed", () => {
    recordLiveValue(portfolio({ active_run: { run_id: "r1", status: "running" } }));
    recordLiveValue(portfolio({ prices_unavailable: ["AAPL"] }));
    recordLiveValue(portfolio({ market: { source: "massive", is_market_open: false } }));
    expect(liveValues(portfolio())).toEqual([]);
  });

  it("starts over for another account", () => {
    recordLiveValue(portfolio(), new Date("2026-12-31T15:00:30Z"));
    const other = portfolio({ starting_cash: 10_000, time_series: [{ t: "2026-12-30T10:00:00Z", value: 10_000 }] });
    expect(liveValues(other)).toEqual([]);
  });

  it("joins the dashed live line to the last saved point", () => {
    const [xs, saved, live] = chartData(
      [
        { t: "2026-12-31T14:00:00Z", value: 25_000 },
        { t: "2026-12-31T15:00:00Z", value: 24_951 },
      ],
      [{ t: "2026-12-31T15:00:30Z", value: 24_960 }],
    );
    expect(xs).toHaveLength(3);
    expect(saved).toEqual([25_000, 24_951, null]);
    expect(live).toEqual([null, 24_951, 24_960]);
    expect(chartData([{ t: "2026-12-31T14:00:00Z", value: 1 }], [])[2]).toEqual([null]);
  });
});

// Portfolio value line chart (uPlot), ported from the reference chart.ts. The line and
// its soft fill are green or red by whether the portfolio is up overall. Saved points (after
// trades and runs) draw as a solid line; live points from the dashboard's refreshes, which are
// never saved, continue it as a dashed line from the last saved point.

import { useEffect, useRef } from "react";
import uPlot, { type Options } from "uplot";
import "uplot/dist/uPlot.min.css";

const MIN_HEIGHT = 200;

function getVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function hexToRgba(hex: string, alpha: number): string {
  const h = hex.replace("#", "");
  const r = parseInt(h.slice(0, 2), 16);
  const g = parseInt(h.slice(2, 4), 16);
  const b = parseInt(h.slice(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function numbers(ys: unknown): number[] {
  return Array.isArray(ys) ? ys.filter((v): v is number => typeof v === "number") : [];
}

function isUp(u: uPlot): boolean {
  // The first saved value against the newest value, live if there is one.
  const saved = numbers(u.data[1]);
  const live = numbers(u.data[2]);
  const first = saved[0] ?? live[0];
  const last = live.length ? live[live.length - 1] : saved[saved.length - 1];
  return first !== undefined && last !== undefined && (saved.length + live.length > 1) ? last >= first : true;
}

type Point = { t: string; value: number };

// One shared x axis: saved values (null after the last saved point) and live values (null
// before it, starting at the last saved point so the dashed line joins the solid one).
export function chartData(points: Point[], live: Point[]): [number[], (number | null)[], (number | null)[]] {
  const xs: number[] = [];
  const saved: (number | null)[] = [];
  const liveYs: (number | null)[] = [];
  points.forEach((p, i) => {
    xs.push(new Date(p.t).getTime() / 1000);
    saved.push(p.value);
    liveYs.push(live.length && i === points.length - 1 ? p.value : null);
  });
  for (const p of live) {
    xs.push(new Date(p.t).getTime() / 1000);
    saved.push(null);
    liveYs.push(p.value);
  }
  return [xs, saved, liveYs];
}

function trendColor(u: uPlot): string {
  const up = isUp(u);
  return getVar(up ? "--trend-up" : "--trend-down") || (up ? "#3fbf7f" : "#e05560");
}

function fillGradient(u: uPlot): CanvasGradient {
  const color = trendColor(u);
  const { ctx, bbox } = u;
  const grad = ctx.createLinearGradient(0, bbox.top, 0, bbox.top + bbox.height);
  grad.addColorStop(0, hexToRgba(color, 0.28));
  grad.addColorStop(1, hexToRgba(color, 0));
  return grad;
}

function formatCompact(n: number): string {
  if (n >= 1_000_000) return `$${(n / 1_000_000).toFixed(2)}M`;
  return `$${Math.round(n).toLocaleString("en-US")}`;
}

export function PortfolioChart({ points, live = [] }: { points: Point[]; live?: Point[] }) {
  const host = useRef<HTMLDivElement>(null);
  const plot = useRef<uPlot | null>(null);

  useEffect(() => {
    if (!host.current || typeof window === "undefined" || !("ResizeObserver" in window)) return;
    const el = host.current;
    const opts: Options = {
      width: 1,
      height: 1,
      pxAlign: false,
      cursor: { show: false },
      legend: { show: false },
      scales: {
        x: { time: true, range: (_u, min, max) => (min === max ? [min - 300, max + 30] : [min, max]) },
        y: {
          range: (_u, min, max) =>
            min === max ? [min - 100, max + 100] : [min - (max - min) * 0.1, max + (max - min) * 0.1],
        },
      },
      axes: [
        { stroke: () => getVar("--fg-muted") || "#8a93a1", grid: { stroke: () => getVar("--grid") || "#232831" } },
        {
          stroke: () => getVar("--fg-muted") || "#8a93a1",
          grid: { stroke: () => getVar("--grid") || "#232831" },
          size: 72,
          values: (_u, splits) => splits.map(formatCompact),
        },
      ],
      series: [
        {},
        { label: "Saved", stroke: (u) => trendColor(u), fill: (u) => fillGradient(u), width: 2 },
        { label: "Live", stroke: (u) => trendColor(u), width: 2, dash: [6, 5], points: { show: false } },
      ],
    };
    const p = new uPlot(opts, [[], [], []], el);
    plot.current = p;
    const sync = () => {
      const rect = el.getBoundingClientRect();
      if (rect.width > 0) p.setSize({ width: Math.floor(rect.width), height: Math.max(MIN_HEIGHT, Math.floor(rect.height)) });
    };
    const ro = new ResizeObserver(sync);
    ro.observe(el);
    requestAnimationFrame(() => requestAnimationFrame(sync));
    const redraw = () => p.redraw();
    window.addEventListener("themechange", redraw);
    return () => {
      ro.disconnect();
      window.removeEventListener("themechange", redraw);
      p.destroy();
      plot.current = null;
    };
  }, []);

  useEffect(() => {
    plot.current?.setData(chartData(points, live));
  }, [points, live]);

  const all = [...points, ...live];

  return (
    <div
      className="chart"
      ref={host}
      role="img"
      aria-label={
        all.length
          ? `Portfolio value chart from ${formatCompact(all[0].value)} to ${formatCompact(all[all.length - 1].value)}${live.length ? ", latest value live and not saved" : ""}`
          : "Portfolio value chart, no data yet"
      }
    />
  );
}

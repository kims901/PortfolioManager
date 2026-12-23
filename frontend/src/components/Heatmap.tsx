// Holdings heatmap, ported from the reference: tile size by market value, color by
// unrealized profit, and a brief flash when a price ticks up or down.

import { useEffect, useRef, useState } from "react";
import type { Holding } from "../api";

const FLASH_MS = 600;

function formatMoney(n: number): string {
  if (n >= 1_000_000) return `$${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `$${(n / 1_000).toFixed(1)}k`;
  return `$${n.toFixed(0)}`;
}

export function Heatmap({ holdings }: { holdings: Holding[] }) {
  const previous = useRef<Record<string, number>>({});
  const [flashes, setFlashes] = useState<Record<string, "up" | "down">>({});

  useEffect(() => {
    const next: Record<string, "up" | "down"> = {};
    for (const h of holdings) {
      const before = previous.current[h.symbol];
      if (before !== undefined && h.price !== null && h.price !== before) next[h.symbol] = h.price > before ? "up" : "down";
    }
    previous.current = Object.fromEntries(holdings.filter((h) => h.price !== null).map((h) => [h.symbol, h.price as number]));
    if (Object.keys(next).length === 0) return;
    // Show the flash for one animation cycle, then clear it.
    const show = setTimeout(() => setFlashes(next), 0);
    const clear = setTimeout(() => setFlashes({}), FLASH_MS);
    return () => {
      clearTimeout(show);
      clearTimeout(clear);
    };
  }, [holdings]);

  if (holdings.length === 0) {
    return <div className="heatmap" data-empty="true" role="note" aria-label="No holdings" />;
  }
  const total = holdings.reduce((s, h) => s + (h.market_value ?? 0), 0);
  return (
    <ul className="heatmap" aria-label="Holdings by value" style={{ listStyle: "none" }}>
      {holdings.map((h) => {
        const share = total > 0 ? (h.market_value ?? 0) / total : 1 / holdings.length;
        const pnl = h.unrealized_pnl ?? 0;
        const flash = flashes[h.symbol];
        return (
          <li
            key={h.symbol}
            className={`heatmap-tile${flash ? ` flash-${flash}` : ""}`}
            data-pnl={pnl >= 0 ? "up" : "down"}
            style={{ flexGrow: Math.max(0.05, share) }}
            title={`${h.symbol}: ${h.quantity} shares, avg cost $${h.avg_cost.toFixed(2)}, unrealized ${pnl >= 0 ? "+" : ""}${pnl.toFixed(2)}`}
          >
            <span className="heatmap-ticker">{h.symbol}</span>
            <span className="heatmap-value">
              <span>
                {h.market_value !== null ? formatMoney(h.market_value) : "no price"}
                <span className="sr-only">, {pnl >= 0 ? "profit" : "loss"} of {Math.abs(pnl).toFixed(2)} dollars</span>
              </span>
              {h.cost > 0 && (
                <span className="heatmap-pnl" aria-hidden="true">
                  {pnl >= 0 ? "+" : ""}
                  {((pnl / h.cost) * 100).toFixed(1)}%
                </span>
              )}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

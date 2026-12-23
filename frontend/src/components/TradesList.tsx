// Recent trades with their written rationale, newest first.

import type { Trade } from "../api";

function shortDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso.slice(5, 10) : d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

export function TradesList({ trades }: { trades: Trade[] }) {
  if (trades.length === 0) {
    return (
      <div className="txns">
        <div className="txn-empty">No trades yet</div>
      </div>
    );
  }
  return (
    <ul className="txns" aria-label="Recent trades">
      {trades.map((t) => (
        <li className="txn-item" key={t.trade_id}>
          <div className="txn-row">
            <span className="pill txn-side" data-tone={t.side === "buy" ? "up" : "down"} data-side={t.side}>
              {t.side.toUpperCase()}
            </span>
            <span className="txn-detail">
              {t.quantity} {t.symbol} @ ${t.price.toFixed(2)}
            </span>
            {t.side === "sell" && t.realized_pnl !== null && (
              <span className="txn-pnl" data-tone={t.realized_pnl >= 0 ? "up" : "down"}>
                {t.realized_pnl >= 0 ? "+" : "-"}${Math.abs(t.realized_pnl).toFixed(2)}
              </span>
            )}
            <span className="txn-date">{shortDate(t.timestamp)}</span>
          </div>
          <p className="txn-rationale">{t.rationale}</p>
        </li>
      ))}
    </ul>
  );
}

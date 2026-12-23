// Recent trades with their written rationale, newest first.

import type { Trade } from "../api";

export function TradesList({ trades }: { trades: Trade[] }) {
  if (trades.length === 0) {
    return (
      <div className="txns">
        <div className="txn-empty">No trades yet</div>
      </div>
    );
  }
  return (
    <ul className="txns" aria-label="Recent trades" style={{ listStyle: "none", margin: 0 }}>
      {trades.map((t) => (
        <li className="txn-item" key={t.trade_id}>
          <div className="txn-row">
            <span className="txn-date">{t.timestamp.slice(5, 10)}</span>
            <span className="txn-side" data-side={t.side}>
              {t.side.toUpperCase()}
            </span>
            <span className="txn-detail">
              {t.quantity} {t.symbol} @ ${t.price.toFixed(2)}
              {t.side === "sell" && t.realized_pnl !== null
                ? ` (${t.realized_pnl >= 0 ? "+" : "-"}$${Math.abs(t.realized_pnl).toFixed(2)})`
                : ""}
            </span>
          </div>
          <p className="txn-rationale">{t.rationale}</p>
        </li>
      ))}
    </ul>
  );
}

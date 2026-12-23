// Color-coded activity log, ported from the reference log.ts. Colors come from the
// theme by event type, so they stay readable in light and dark mode.

import { useEffect, useRef } from "react";
import type { LogRow } from "../api";
import { clockTime } from "../format";

export function ActivityLog({ rows }: { rows: LogRow[] }) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (host.current) host.current.scrollTop = host.current.scrollHeight;
  }, [rows]);
  return (
    <div className="log" ref={host} role="log" aria-live="polite" aria-label="Activity log" tabIndex={0}>
      {rows.length === 0 ? (
        <div className="log-empty">Waiting for activity</div>
      ) : (
        rows.map((row, i) => (
          <div className="log-row" key={`${row.datetime}-${i}`}>
            <span className="log-time">{clockTime(row.datetime)}</span>
            <span className="log-type" data-type={row.type}>
              {row.type.replace("_", " ")}
            </span>
            <span className="log-text" title={row.message}>
              {row.message}
            </span>
          </div>
        ))
      )}
    </div>
  );
}

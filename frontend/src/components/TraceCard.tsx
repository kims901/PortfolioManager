// The dashboard's Trace card: one run's spans (the run, each agent Lambda call, step, agent,
// model call and tool call) as a collapsible tree with a timeline bar for each, under four
// counts. It reads GET /api/runs/{id}/trace once per pick and refreshes when the run ends, so
// it adds no polling while a run works (Refresh asks again on demand).

import { useMemo, useState } from "react";
import type { Run, RunTrace, TraceCount, TraceKind, TraceSpan } from "../api";
import { duration } from "../format";
import { useRecentRuns, useRunTrace } from "../hooks";

const KIND_LABELS: Record<TraceKind, string> = {
  run: "Run",
  lambda: "Lambda",
  step: "Step",
  agent: "Agent",
  llm: "LLM",
  tool: "Tool",
};

// Rows that start collapsed once a run is over: an agent's model and tool calls.
const COLLAPSED_KINDS: TraceKind[] = ["agent"];

const isSkipped = (run: Run) => run.status.startsWith("skipped");

function runLabel(run: Run): string {
  const when = run.started_at ?? run.created_at;
  const time = when ? new Date(when).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : run.run_id;
  const mode = run.mode ? ` · ${run.mode}` : "";
  return `${time}${mode} · ${run.status.replace(/_/g, " ")}`;
}

function Tile({ label, count, detail }: { label: string; count: TraceCount | undefined; detail?: string }) {
  const names = count?.names.join(", ") || "None";
  return (
    <div className="trace-tile">
      <div className="trace-tile-count">
        <strong>{count?.count ?? 0}</strong>
        <span>{label}</span>
      </div>
      <small title={detail ?? names}>{detail ?? names}</small>
    </div>
  );
}

function SpanRow({
  span,
  total,
  childrenOf,
  collapsed,
  toggle,
}: {
  span: TraceSpan;
  total: number;
  childrenOf: Map<string, TraceSpan[]>;
  collapsed: Set<string>;
  toggle: (id: string) => void;
}) {
  const kids = childrenOf.get(span.id) ?? [];
  const open = kids.length > 0 && !collapsed.has(span.id);
  const running = span.duration_ms === null;
  const left = Math.min(100, Math.max(0, (span.start_ms / total) * 100));
  const end = running ? total : span.start_ms + (span.duration_ms ?? 0);
  const width = Math.max(0.7, Math.min(100 - left, ((end - span.start_ms) / total) * 100));
  const detail = [span.server ? `server ${span.server}` : null, span.model, span.tokens ? `${span.tokens.toLocaleString()} tokens` : null]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className={`trace-span trace-${span.kind}${span.error ? " trace-error" : ""}${running ? " trace-running" : ""}`}>
      <div className="trace-row" title={detail || undefined}>
        <span className="trace-label">
          {kids.length > 0 ? (
            <button
              type="button"
              className="trace-toggle"
              aria-expanded={open}
              aria-label={`${open ? "Collapse" : "Expand"} ${span.name}`}
              onClick={() => toggle(span.id)}
            >
              {open ? "▾" : "▸"}
            </button>
          ) : (
            <span className="trace-toggle" aria-hidden="true" />
          )}
          <span className="trace-kind">{KIND_LABELS[span.kind]}</span>
          <span className="trace-name">{span.name}</span>
          {span.server && <span className="trace-server">{span.server}</span>}
        </span>
        <span className="trace-duration">{running ? "running" : duration(span.duration_ms ?? 0)}</span>
        <span className="trace-track" aria-hidden="true">
          <i style={{ left: `${left.toFixed(2)}%`, width: `${width.toFixed(2)}%` }} />
        </span>
      </div>
      {open && (
        <ul className="trace-children">
          {kids.map((k) => (
            <SpanRow key={k.id} span={k} total={total} childrenOf={childrenOf} collapsed={collapsed} toggle={toggle} />
          ))}
        </ul>
      )}
    </li>
  );
}

export function TraceView({ trace, onRefresh, refreshing }: { trace: RunTrace; onRefresh?: () => void; refreshing?: boolean }) {
  const childrenOf = useMemo(() => {
    const map = new Map<string, TraceSpan[]>();
    for (const s of trace.spans) {
      if (s.parent_id) map.set(s.parent_id, [...(map.get(s.parent_id) ?? []), s]);
    }
    return map;
  }, [trace.spans]);
  const parents = useMemo(() => trace.spans.filter((s) => childrenOf.has(s.id)).map((s) => s.id), [trace.spans, childrenOf]);
  const defaultCollapsed = useMemo(
    () => new Set(trace.active ? [] : trace.spans.filter((s) => COLLAPSED_KINDS.includes(s.kind) && childrenOf.has(s.id)).map((s) => s.id)),
    [trace.spans, trace.active, childrenOf],
  );
  const [collapsed, setCollapsed] = useState<Set<string> | null>(null);
  const shown = collapsed ?? defaultCollapsed;
  const toggle = (id: string) => {
    const next = new Set(shown);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setCollapsed(next);
  };

  const summary = trace.summary;
  if (!summary || trace.spans.length === 0) {
    return (
      <p className="trace-empty">
        {trace.active
          ? "The trace fills in as the agents work."
          : "This run has no trace: it stopped before any agent worked, or it ran before traces were saved."}
      </p>
    );
  }
  const total = Math.max(summary.duration_ms, 1);
  const roots = trace.spans.filter((s) => s.parent_id === null);
  const models = summary.llm_calls.names.join(", ") || "None";

  return (
    <div className="trace-view">
      <div className="trace-head">
        <span className="trace-id" title="Trace ID (the run ID)">
          {trace.run_id}
        </span>
        <span className="trace-total">{trace.active ? "In progress" : duration(summary.duration_ms)}</span>
        <span className="trace-track trace-root-track" aria-hidden="true">
          <i style={{ left: 0, width: "100%" }} />
        </span>
      </div>
      <div className="trace-tiles">
        <Tile label="Agents" count={summary.agents} />
        <Tile label="Lambda calls" count={summary.lambdas} />
        <Tile label="LLM calls" count={summary.llm_calls} detail={models} />
        <Tile label="Tool calls" count={summary.tool_calls} />
      </div>
      <div className="trace-controls">
        <button type="button" className="trace-pill" onClick={() => setCollapsed(new Set())}>
          Expand all
        </button>
        <button type="button" className="trace-pill" onClick={() => setCollapsed(new Set(parents))}>
          Collapse all
        </button>
        <span className="trace-tokens">{summary.tokens.toLocaleString()} tokens</span>
        {summary.errors > 0 && (
          <span className="trace-errors">
            {summary.errors} span{summary.errors === 1 ? "" : "s"} failed
          </span>
        )}
        {trace.active && onRefresh && (
          <button type="button" className="btn btn-ghost btn-sm" onClick={onRefresh} disabled={refreshing}>
            {refreshing ? "Refreshing…" : "Refresh"}
          </button>
        )}
      </div>
      <ul className="trace-tree" aria-label="Trace spans">
        {roots.map((s) => (
          <SpanRow key={s.id} span={s} total={total} childrenOf={childrenOf} collapsed={shown} toggle={toggle} />
        ))}
      </ul>
    </div>
  );
}

export function TraceCard() {
  const runs = useRecentRuns();
  const [picked, setPicked] = useState<string | null>(null);
  const list = runs.data ?? [];
  const runId = picked ?? list.find((r) => !isSkipped(r))?.run_id ?? list[0]?.run_id ?? null;
  const trace = useRunTrace(runId);

  return (
    <section className="card" aria-label="Trace">
      <div className="card-head">
        <div>
          <h2>Trace</h2>
          <span className="card-meta">Agent calls, steps, agents, LLM and tool calls of a run, as they ran.</span>
        </div>
        {list.length > 0 && (
          <label className="trace-picker">
            <span className="label">Run</span>
            <select value={runId ?? ""} onChange={(e) => setPicked(e.target.value)}>
              {list.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {runLabel(r)}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {runs.isPending ? (
        <p className="trace-empty">Loading runs…</p>
      ) : list.length === 0 ? (
        <p className="trace-empty">The trace of each agent, model call and tool call appears here after your first run.</p>
      ) : trace.isPending ? (
        <p className="trace-empty">Loading the trace…</p>
      ) : trace.isError ? (
        <p className="error" role="alert">
          Could not load the trace: {(trace.error as Error).message}
        </p>
      ) : (
        <TraceView key={runId} trace={trace.data} onRefresh={() => void trace.refetch()} refreshing={trace.isFetching} />
      )}
    </section>
  );
}

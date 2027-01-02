// The Run now overlay: the Planner, Researcher and Trader as three cards, each showing
// whether it is waiting, working, done, failed or skipped. It follows the real run record
// (its status and its `agent` field) through `useRun`, which polls until the run ends.
// While the run works, Cancel run stops it (POST /api/runs/{id}/cancel). Each card also shows
// the agent's live activity (AgentFeed, from GET /api/runs/{id}/events).

import { useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, SERVER_UNREACHABLE, type AgentId, type Run, type RunMode } from "../api";
import { isRunOver, useCancelRun, usePortfolio, useRun, useRunEvents, useSettings } from "../hooks";
import { AgentArt } from "./AgentArt";
import { AgentFeed, agentActivity } from "./AgentFeed";
import { Icon } from "./Icons";

type AgentState = "waiting" | "working" | "done" | "failed" | "skipped" | "cancelled";

const AGENTS: { id: AgentId; name: string; role: string; icon: (s?: number) => ReactNode }[] = [
  { id: "planner", name: "Planner", role: "Checks the portfolio and picks what to research", icon: Icon.note },
  { id: "researcher", name: "Researcher", role: "Searches news and market data for a brief", icon: Icon.search },
  { id: "trader", name: "Trader", role: "Decides the trades and updates the strategy", icon: Icon.trend },
];

const STATE_LABELS: Record<AgentState, [string, string]> = {
  waiting: ["Waiting", ""],
  working: ["Working", "accent"],
  done: ["Done", "up"],
  failed: ["Failed", "down"],
  skipped: ["Skipped", ""],
  cancelled: ["Cancelled", "warn"],
};

const MODES: { id: RunMode; name: string; hint: string }[] = [
  { id: "trade", name: "Trade", hint: "Looks for new opportunities that fit the strategy." },
  { id: "rebalance", name: "Rebalance", hint: "Reviews the holdings and adjusts them to the strategy." },
];

// Before Start run: the account's next mode is picked, and the user can switch it for this run.
// The choice is not saved; after a good run the next mode switches from the mode that ran.
function ModeSwitch({
  mode,
  nextMode,
  onChange,
}: {
  mode: RunMode;
  nextMode: RunMode;
  onChange: (mode: RunMode) => void;
}) {
  const picked = MODES.find((m) => m.id === mode) ?? MODES[0];
  return (
    <div className="run-mode">
      <span className="label" id="run-mode-label">
        Mode for this run
      </span>
      <div className="mode-switch" role="radiogroup" aria-labelledby="run-mode-label">
        {MODES.map((m) => (
          <button
            key={m.id}
            type="button"
            role="radio"
            aria-checked={mode === m.id}
            className={mode === m.id ? "mode-option active" : "mode-option"}
            onClick={() => onChange(m.id)}
          >
            {m.name}
            {m.id === nextMode && <span className="mode-next">Next</span>}
          </button>
        ))}
      </div>
      <p className="muted run-mode-hint">
        {picked.hint}
        {mode !== nextMode && " This choice is for this run only."}
      </p>
    </div>
  );
}

const SKIP_REASONS: Record<string, string> = {
  skipped_market_closed: "The market is closed, so the run stopped before any agent started.",
  skipped_locked: "Another run was already in progress, so this one stopped.",
  skipped_limit: "The daily run limit is reached, so this run stopped.",
  skipped_not_premium: "Scheduled runs need a Premium account, so your schedule is paused.",
  skipped_not_ready: "Pick a starting style first.",
};

export function agentStates(run: Run | undefined): Record<AgentId, AgentState> {
  const order: AgentId[] = ["planner", "researcher", "trader"];
  const states = { planner: "waiting", researcher: "waiting", trader: "waiting" } as Record<AgentId, AgentState>;
  if (!run) return states;
  const status = run.status;
  if (status === "succeeded") return { planner: "done", researcher: "done", trader: "done" };
  if (status.startsWith("skipped")) return { planner: "skipped", researcher: "skipped", trader: "skipped" };
  const current: AgentId = status === "research_failed" ? "researcher" : (run.agent ?? "planner");
  const at = order.indexOf(current);
  const failed = isRunOver(status);
  const stoppedAs: AgentState = status === "cancelled" ? "cancelled" : "failed";
  order.forEach((id, i) => {
    if (i < at) states[id] = "done";
    else if (i === at) states[id] = failed ? stoppedAs : "working";
    else states[id] = failed ? "skipped" : "waiting";
  });
  return states;
}

function clip(text: string | null | undefined, n = 220): string {
  if (!text) return "";
  return text.length > n ? `${text.slice(0, n).trimEnd()}…` : text;
}

function agentDetail(id: AgentId, state: AgentState, run: Run | undefined): string {
  if (!run) return "";
  if (state === "failed") return run.error || "This step failed.";
  if (state === "cancelled") return "Stopped here when you cancelled the run.";
  if (id === "planner" && run.focus) return `Focus: ${clip(run.focus.focus, 160)}`;
  if (id === "researcher" && run.brief) {
    const n = run.brief.sources.length;
    return `${clip(run.brief.summary, 200)}${n ? ` (${n} source${n === 1 ? "" : "s"})` : ""}`;
  }
  if (id === "trader" && state === "done") {
    const trades = run.trades ?? 0;
    const head = `${trades} trade${trades === 1 ? "" : "s"}.`;
    return run.appraisal ? `${head} ${clip(run.appraisal, 200)}` : head;
  }
  return "";
}

function headline(
  run: Run | undefined,
  startError: string | null,
  starting: boolean,
  ready: boolean,
): [string, string] {
  if (startError) return ["Could not start the run", startError];
  if (ready) return ["Ready to start a run", "The Planner, Researcher and Trader work in turn. Press Start run to begin."];
  if (starting || !run) return ["Starting the run…", "Sending the request to the backend."];
  if (run.status === "queued") return ["Run queued", "The Planner is about to start."];
  if (run.status === "running") {
    const name = AGENTS.find((a) => a.id === (run.agent ?? "planner"))?.name ?? "Planner";
    return [`${name} is working`, `${run.mode ? `A ${run.mode} run. ` : ""}Hide keeps it going; Cancel run stops it.`];
  }
  if (run.status === "succeeded") {
    const trades = run.trades ?? 0;
    return ["Run finished", `${trades} trade${trades === 1 ? "" : "s"}${run.duration_s ? ` in ${Math.round(run.duration_s)} s` : ""}.`];
  }
  if (run.status.startsWith("skipped")) return ["Run skipped", SKIP_REASONS[run.status] ?? run.error ?? ""];
  if (run.status === "cancelled") return ["Run cancelled", "You stopped this run. Any trade it made before that stays."];
  return ["Run failed", run.error || "The run stopped with an error."];
}

export function RunOverlay({
  runId,
  starting,
  startError,
  onClose,
  onStart,
  startPressed = true,
  mode,
  nextMode = "trade",
  onModeChange,
}: {
  runId: string | null;
  starting: boolean;
  startError: string | null;
  onClose: () => void;
  onStart?: () => void; // starts the run; the window opens without starting one
  startPressed?: boolean; // Start run was pressed (or a run is already going): the button stays disabled
  mode?: RunMode; // the mode Start run will use; shown with a switch until the run starts
  nextMode?: RunMode; // the account's next mode, picked when the window opens
  onModeChange?: (mode: RunMode) => void;
}) {
  const query = useRun(runId);
  const run = query.data;
  const models = useSettings().data?.models ?? [];
  // Same cached query as the header's market badge. With RUN_NOW_WHEN_MARKET_IS_CLOSED on, Run now
  // still starts when the market is closed; the window only says which prices the run will use.
  const market = usePortfolio().data?.market;
  const closedLive =
    market?.source === "massive" && market.is_market_open === false && market.run_now_when_closed !== false;
  const modelLabel = (id: string | null | undefined) => (id ? (models.find((m) => m.id === id)?.label ?? id) : null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const startRef = useRef<HTMLButtonElement>(null);
  const cancel = useCancelRun();
  const canCancel = !!runId && !!run && !isRunOver(run.status);
  const cancelError = cancel.isError
    ? cancel.error instanceof ApiError
      ? cancel.error.message
      : SERVER_UNREACHABLE
    : null;
  const states = agentStates(run);
  const ready = !runId && !starting && !startError && !startPressed; // waiting for Start run
  const over = !!startError || isRunOver(run?.status) || ready;
  const live = !!run && !isRunOver(run.status);
  const events = useRunEvents(startError ? null : runId, live).data ?? [];
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [live]);
  const [title, sub] = headline(
    run,
    startError ?? (query.isError ? (query.error as Error).message : null),
    starting,
    ready,
  );
  const tone = startError || run?.status === "failed" || run?.status === "research_failed" ? "down" : over ? "up" : "accent";

  useEffect(() => {
    (startRef.current && !startRef.current.disabled ? startRef.current : closeRef.current)?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="run-overlay" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="run-panel" role="dialog" aria-modal="true" aria-labelledby="run-overlay-title">
        <div className="run-panel-head">
          <div>
            <span className="label">Run now</span>
            <h2 id="run-overlay-title">{title}</h2>
            {sub && (
              <p className={tone === "down" ? "error" : "muted"} role={tone === "down" ? "alert" : undefined}>
                {sub}
              </p>
            )}
          </div>
          <div className="row run-panel-actions">
            {onStart && (
              <button
                ref={startRef}
                className="btn btn-primary"
                disabled={startPressed || starting}
                onClick={onStart}
              >
                {starting ? "Starting…" : startPressed ? "Run started" : "Start run"}
              </button>
            )}
            {canCancel && (
              <button className="btn btn-danger" disabled={cancel.isPending} onClick={() => cancel.mutate(runId)}>
                {cancel.isPending ? "Cancelling…" : "Cancel run"}
              </button>
            )}
            <button ref={closeRef} className={over && !ready ? "btn btn-primary" : "btn"} onClick={onClose}>
              {over ? "Close" : "Hide"}
            </button>
          </div>
        </div>
        {ready && mode && onModeChange && <ModeSwitch mode={mode} nextMode={nextMode} onChange={onModeChange} />}
        {ready && closedLive && (
          <p className="muted run-mode-hint run-market-note">
            The market is closed, so this run uses the latest prices (usually the last close) and any trades fill at
            those prices.
          </p>
        )}
        {cancelError && (
          <p className="error run-cancel-error" role="alert">
            Could not cancel the run: {cancelError}
          </p>
        )}

        <ol className="agent-flow" aria-label="Agents in this run">
          {AGENTS.map((a) => {
            const state = startError ? "waiting" : states[a.id];
            const [label, pillTone] = STATE_LABELS[state];
            const detail = agentDetail(a.id, state, run);
            const model = modelLabel(
              a.id === "trader" ? run?.model : a.id === "researcher" ? run?.researcher_model : run?.planner_model,
            );
            return (
              <li key={a.id} className="agent-card" data-state={state}>
                <div className="agent-top">
                  <span className="agent-icon" aria-hidden="true">
                    {state === "done" ? Icon.check(18) : a.icon(18)}
                  </span>
                  <span className="pill" data-tone={pillTone || undefined}>
                    {state === "working" && <span className="agent-dot" aria-hidden="true" />}
                    {label}
                  </span>
                </div>
                <AgentArt id={a.id} />
                <h3>{a.name}</h3>
                <p className="agent-role">{a.role}</p>
                {model && <p className="agent-model">{model}</p>}
                {detail && <p className={state === "failed" ? "agent-detail error" : "agent-detail"}>{detail}</p>}
                <AgentFeed activity={agentActivity(events, a.id)} working={state === "working"} now={now} />
              </li>
            );
          })}
        </ol>
      </div>
    </div>
  );
}

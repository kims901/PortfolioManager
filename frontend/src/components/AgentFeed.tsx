// The live activity inside each agent card of the Run now window: the agent's tool calls
// (by name, never their arguments), trades and steps as they happen, a "Thinking" line while
// the model works, and how long the agent has worked. Built from GET /api/runs/{id}/events.

import type { AgentId, RunEvent } from "../api";

// Plain words for the tools the agents use. Unknown tools (such as live market-data tools)
// show their own name.
const TOOL_LABELS: Record<string, string> = {
  tavily_search: "Searching the web",
  fetch: "Reading a web page",
  search_nodes: "Checking its memory",
  open_nodes: "Checking its memory",
  read_graph: "Checking its memory",
  create_entities: "Saving notes to memory",
  add_observations: "Saving notes to memory",
  create_relations: "Saving notes to memory",
  lookup_share_price: "Looking up a share price",
  get_balance: "Checking cash",
  get_holdings: "Checking holdings",
  buy_shares: "Placing a buy order",
  sell_shares: "Placing a sell order",
  change_strategy: "Updating the strategy",
  push: "Sending you a notification",
  Researcher: "Asking the Researcher a follow-up",
};

const WORKFLOW_LABELS: Record<string, string> = {
  plan: "Started planning",
  "research-initial": "Started the research",
  "research-followup": "Started a follow-up for the Trader",
  "trade-run": "Started trading",
  "rebalance-run": "Started rebalancing",
};

export function toolLabel(tool: string): string {
  const known = TOOL_LABELS[tool];
  if (known) return known;
  const words = tool.replace(/[_-]+/g, " ").trim();
  return words ? `Using ${words}` : "Using a tool";
}

export interface FeedLine {
  key: string;
  at: string;
  text: string;
  status: "running" | "done" | "error" | "trade" | "note";
}

export interface AgentActivity {
  lines: FeedLine[];
  tools: number;
  modelCalls: number;
  thinking: boolean; // the newest event is a model call that is still going
  firstAt: string | null;
  lastAt: string | null;
}

export function agentActivity(events: RunEvent[], agent: AgentId): AgentActivity {
  const mine = events.filter((e) => e.agent === agent);
  const lines: FeedLine[] = [];
  let tools = 0;
  let modelCalls = 0;
  let openModelCalls = 0;
  mine.forEach((e, i) => {
    const key = `${e.at}-${i}`;
    if (e.kind === "function" && e.tool) {
      if (e.phase === "start") {
        tools += 1;
        lines.push({ key, at: e.at, text: toolLabel(e.tool), status: "running" });
      } else if (e.phase === "end") {
        const open = [...lines].reverse().find((l) => l.status === "running" && l.text === toolLabel(e.tool ?? ""));
        if (open) open.status = / error/.test(e.message) ? "error" : "done";
      }
    } else if (e.kind === "generation") {
      if (e.phase === "start") {
        modelCalls += 1;
        openModelCalls += 1;
      } else if (e.phase === "end") {
        openModelCalls = Math.max(0, openModelCalls - 1);
      }
    } else if (e.kind === "account") {
      lines.push({ key, at: e.at, text: e.message, status: "trade" });
    } else if (e.kind === "trace") {
      const started = /^Started: (.+)$/.exec(e.message);
      if (started) {
        const label = WORKFLOW_LABELS[started[1]];
        if (label) lines.push({ key, at: e.at, text: label, status: "note" });
      } else if (!e.message.startsWith("Ended: ")) {
        lines.push({ key, at: e.at, text: e.message, status: "note" });
      }
    }
  });
  return {
    lines,
    tools,
    modelCalls,
    thinking: openModelCalls > 0,
    firstAt: mine[0]?.at ?? null,
    lastAt: mine[mine.length - 1]?.at ?? null,
  };
}

export function elapsed(fromIso: string | null, toMs: number): string {
  if (!fromIso) return "";
  const s = Math.max(0, Math.round((toMs - Date.parse(fromIso)) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

const SHOWN = 4;

export function AgentFeed({ activity, working, now }: { activity: AgentActivity; working: boolean; now: number }) {
  const { lines, tools, modelCalls, thinking, firstAt, lastAt } = activity;
  if (!firstAt) {
    return working ? (
      <div className="agent-feed">
        <p className="feed-line" data-status="running">
          <span className="feed-mark" aria-hidden="true" />
          Getting started
        </p>
      </div>
    ) : null;
  }
  const shown = lines.slice(-SHOWN);
  const hidden = lines.length - shown.length;
  const end = working ? now : Date.parse(lastAt ?? firstAt);
  const stats = [
    tools ? `${tools} tool call${tools === 1 ? "" : "s"}` : "",
    modelCalls ? `${modelCalls} model call${modelCalls === 1 ? "" : "s"}` : "",
    elapsed(firstAt, end),
  ].filter(Boolean);
  return (
    <div className="agent-feed">
      <p className="feed-stats">{stats.join(" · ")}</p>
      <ol className="feed-lines" aria-live={working ? "polite" : "off"}>
        {hidden > 0 && <li className="feed-more">{hidden} earlier step{hidden === 1 ? "" : "s"}</li>}
        {shown.map((l) => (
          <li key={l.key} className="feed-line" data-status={working || l.status !== "running" ? l.status : "done"}>
            <span className="feed-mark" aria-hidden="true" />
            <span className="feed-text">{l.text}</span>
            <span className="feed-time">+{elapsed(firstAt, Date.parse(l.at))}</span>
          </li>
        ))}
        {working && thinking && (
          <li className="feed-line" data-status="thinking">
            <span className="feed-mark" aria-hidden="true" />
            <span className="feed-text">
              Thinking<span className="feed-dots" aria-hidden="true"><i /><i /><i /></span>
            </span>
          </li>
        )}
      </ol>
    </div>
  );
}

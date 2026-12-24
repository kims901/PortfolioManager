// The dashboard: one full-width version of the reference trader panel.

import { useCallback, useState } from "react";
import { ApiError, SERVER_UNREACHABLE, type Holding } from "../api";
import heroPattern from "../assets/hero-pattern.svg";
import { ActivityLog } from "../components/ActivityLog";
import { Loading } from "../components/AuthGate";
import { Heatmap } from "../components/Heatmap";
import { Icon } from "../components/Icons";
import { PortfolioChart } from "../components/PortfolioChart";
import { RunOverlay } from "../components/RunOverlay";
import { TradesList } from "../components/TradesList";
import { money, pct, signedMoney, trend } from "../format";
import { useActivity, usePortfolio, useRunNow, useTrades } from "../hooks";

export function RunNowButton() {
  const run = useRunNow();
  const activity = useActivity();
  const active = activity.data?.active_run;
  const [open, setOpen] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const [demo, setDemo] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  const startError = run.isError ? (run.error instanceof ApiError ? run.error.message : SERVER_UNREACHABLE) : null;

  const onDemo = () => {
    setDemo(true);
    setOpen(true);
  };

  const onClick = () => {
    setDemo(false);
    if (active) {
      run.reset();
      setRunId(active.run_id); // a run is already going: show its agents
    } else {
      setRunId(null);
      run.mutate(undefined, { onSuccess: (r) => setRunId(r.run_id) });
    }
    setOpen(true);
  };

  return (
    <div className="row">
      <button className="btn btn-primary" disabled={run.isPending} onClick={onClick}>
        {active ? `Run in progress (${active.status})` : run.isPending ? "Starting…" : "Run now"}
      </button>
      <button className="btn btn-ghost" onClick={onDemo} title="Replays a sample run. Nothing is traded and AWS isn't called.">
        Watch a demo run
      </button>
      {startError && !open && !demo && (
        <span className="error" role="alert">
          {startError}
        </span>
      )}
      {open && (
        <RunOverlay
          key={demo ? "demo" : "run"}
          runId={demo ? null : runId}
          starting={!demo && run.isPending}
          startError={demo ? null : startError}
          onClose={close}
          demo={demo}
        />
      )}
    </div>
  );
}

const ALLOC_COLORS = ["var(--alloc-1)", "var(--alloc-2)", "var(--alloc-3)", "var(--alloc-4)", "var(--alloc-5)", "var(--alloc-6)"];
const STARTING_CASH = 10_000;

function Allocation({ holdings, cash, total }: { holdings: Holding[]; cash: number; total: number }) {
  const rows = [...holdings]
    .filter((h) => (h.market_value ?? 0) > 0)
    .sort((a, b) => (b.market_value ?? 0) - (a.market_value ?? 0))
    .map((h, i) => ({ name: h.symbol, value: h.market_value ?? 0, color: ALLOC_COLORS[i % ALLOC_COLORS.length] }));
  rows.push({ name: "Cash", value: cash, color: "var(--alloc-cash)" });
  const sum = total > 0 ? total : rows.reduce((s, r) => s + r.value, 0) || 1;
  return (
    <>
      <div className="alloc-bar" role="img" aria-label="Allocation by position">
        {rows.map((r) => (
          <span key={r.name} style={{ width: `${(r.value / sum) * 100}%`, background: r.color }} />
        ))}
      </div>
      <ul className="alloc-list">
        {rows.map((r) => (
          <li key={r.name}>
            <span className="alloc-swatch" style={{ background: r.color }} aria-hidden="true" />
            <span className="alloc-name">{r.name}</span>
            <span className="alloc-pct">{((r.value / sum) * 100).toFixed(1)}%</span>
            <span className="alloc-amt">{money(r.value)}</span>
          </li>
        ))}
      </ul>
    </>
  );
}

function HoldingsTable({ holdings, total }: { holdings: Holding[]; total: number }) {
  if (holdings.length === 0) return null;
  const rows = [...holdings].sort((a, b) => (b.market_value ?? 0) - (a.market_value ?? 0));
  return (
    <div className="table-wrap" style={{ marginTop: 16 }}>
      <table className="holdings-table">
        <thead>
          <tr>
            <th scope="col">Position</th>
            <th scope="col">Shares</th>
            <th scope="col" className="hide-sm">Avg cost</th>
            <th scope="col" className="hide-sm">Price</th>
            <th scope="col">Value</th>
            <th scope="col">Unrealized P/L</th>
            <th scope="col" className="hide-sm">Weight</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((h, i) => {
            const pnl = h.unrealized_pnl ?? 0;
            const pnlPct = h.cost > 0 ? (pnl / h.cost) * 100 : 0;
            return (
              <tr key={h.symbol}>
                <td>
                  <span className="sym">
                    <span className="sym-badge" style={{ background: ALLOC_COLORS[i % ALLOC_COLORS.length] }} aria-hidden="true">
                      {h.symbol.replace(".", "").slice(0, 4)}
                    </span>
                    {h.symbol}
                  </span>
                </td>
                <td>{h.quantity}</td>
                <td className="hide-sm">{money(h.avg_cost, 2)}</td>
                <td className="hide-sm">{h.price !== null ? money(h.price, 2) : "no price"}</td>
                <td>{h.market_value !== null ? money(h.market_value, 2) : "n/a"}</td>
                <td className={pnl >= 0 ? "td-up" : "td-down"}>
                  {pnl >= 0 ? "+" : "-"}
                  {money(Math.abs(pnl), 2)} ({pct(pnlPct)})
                </td>
                <td className="hide-sm">{total > 0 ? (((h.market_value ?? 0) / total) * 100).toFixed(1) : "0.0"}%</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function Home() {
  const portfolio = usePortfolio();
  const trades = useTrades();
  const activity = useActivity();

  if (portfolio.isPending) return <Loading />;
  if (portfolio.isError)
    return (
      <div className="page">
        <p className="error" role="alert">
          Could not load your portfolio: {(portfolio.error as Error).message}
        </p>
      </div>
    );
  const p = portfolio.data;
  const t = trend(p.pnl);
  const invested = p.holdings.reduce((sum, h) => sum + (h.market_value ?? 0), 0);
  const marketLabel = `${p.market.source === "massive" ? "Live prices" : "Simulated prices"} · ${p.market.is_market_open ? "open" : "closed"}`;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Your AI trader</h1>
          <p className="page-sub">A simulated portfolio, researched and traded by your AI trader.</p>
        </div>
        <RunNowButton />
      </div>

      <section className="hero-card" aria-label="Portfolio value">
        <img className="hero-art" src={heroPattern} alt="" />
        <div>
          <span className="label">Portfolio value</span>
          <div className="hero-value">{money(p.portfolio_value)}</div>
          <div className="hero-change">
            <span className="pill" data-tone={t}>
              {signedMoney(p.pnl)}
            </span>
            <span className="pill" data-tone={t}>
              {pct(p.total_return_pct)}
            </span>
            <span>since the start, from {money(STARTING_CASH)} of simulated cash</span>
          </div>
        </div>
        <div className="hero-meta">
          <div>
            <span className="label">Next run</span>
            <strong style={{ textTransform: "capitalize" }}>{p.next_mode}</strong>
          </div>
          <div>
            <span className="label">Strategy</span>
            <strong>Version {p.strategy_version}</strong>
          </div>
          <div>
            <span className="label">Market</span>
            <strong>{marketLabel}</strong>
          </div>
        </div>
      </section>

      <section className="summary" aria-label="Summary">
        <div className="stat">
          <div className="stat-top">
            <span className="label">Cash</span>
            <span className="stat-icon">{Icon.wallet(16)}</span>
          </div>
          <span className="stat-value">{money(p.cash)}</span>
          <span className="stat-foot">Available to invest</span>
        </div>
        <div className="stat">
          <div className="stat-top">
            <span className="label">Invested</span>
            <span className="stat-icon">{Icon.pie(16)}</span>
          </div>
          <span className="stat-value">{money(invested)}</span>
          <span className="stat-foot">At current prices</span>
        </div>
        <div className="stat">
          <div className="stat-top">
            <span className="label">Positions</span>
            <span className="stat-icon">{Icon.layers(16)}</span>
          </div>
          <span className="stat-value">{p.holdings.length}</span>
          <span className="stat-foot">Whole shares only</span>
        </div>
        <div className="stat">
          <div className="stat-top">
            <span className="label">Trader model</span>
            <span className="stat-icon">{Icon.cpu(16)}</span>
          </div>
          <span className="stat-value" style={{ fontSize: 18 }}>
            {p.model_label}
          </span>
          <span className="stat-foot">Researcher: {p.researcher_model_label}</span>
        </div>
      </section>

      <div className="grid-main">
        <section className="card" aria-label="Portfolio value over time">
          <div className="card-head">
            <h2>Value over time</h2>
            <span className="card-meta">Saved after every trade and run</span>
          </div>
          <PortfolioChart points={p.time_series} />
        </section>
        <section className="card" aria-label="Allocation">
          <div className="card-head">
            <h2>Allocation</h2>
            <span className="card-meta">Share of portfolio value</span>
          </div>
          <Allocation holdings={p.holdings} cash={p.cash} total={p.portfolio_value} />
        </section>
      </div>

      <section className="card" aria-label="Holdings">
        <div className="card-head">
          <h2>Holdings</h2>
          <span className="card-meta">Tile size shows value, color shows profit or loss</span>
        </div>
        <Heatmap holdings={p.holdings} />
        <HoldingsTable holdings={p.holdings} total={p.portfolio_value} />
        {p.prices_unavailable.length > 0 && (
          <p className="muted">No real price right now for {p.prices_unavailable.join(", ")}.</p>
        )}
      </section>

      <div className="grid-2">
        <section className="card" aria-label="Current strategy">
          <div className="card-head">
            <h2>Current strategy</h2>
            <span className="pill" data-tone="accent">
              v{p.strategy_version}
            </span>
          </div>
          <p className="panel-text">{p.strategy || "No strategy yet"}</p>
        </section>
        <section className="card" aria-label="Latest appraisal">
          <div className="card-head">
            <h2>Latest appraisal</h2>
            <span className="card-meta">{marketLabel}</span>
          </div>
          <p className="panel-text">{p.latest_appraisal || "The trader has not finished a run yet."}</p>
        </section>
      </div>

      <div className="grid-2">
        <section className="card" aria-label="Recent trades">
          <h2>Recent trades</h2>
          <TradesList trades={trades.data ?? []} />
        </section>
        <section className="card" aria-label="Activity">
          <h2>Activity</h2>
          <ActivityLog rows={activity.data?.logs ?? []} />
        </section>
      </div>
    </div>
  );
}

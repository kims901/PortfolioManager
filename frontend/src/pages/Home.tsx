// The dashboard: one full-width version of the reference trader panel.

import { ApiError } from "../api";
import { ActivityLog } from "../components/ActivityLog";
import { Loading } from "../components/AuthGate";
import { Heatmap } from "../components/Heatmap";
import { PortfolioChart } from "../components/PortfolioChart";
import { TradesList } from "../components/TradesList";
import { money, pct, signedMoney, trend } from "../format";
import { useActivity, usePortfolio, useRunNow, useTrades } from "../hooks";

export function RunNowButton() {
  const run = useRunNow();
  const activity = useActivity();
  const active = activity.data?.active_run;
  return (
    <div className="row">
      <button className="btn btn-primary" disabled={!!active || run.isPending} onClick={() => run.mutate()}>
        {active ? `Run in progress (${active.status})` : run.isPending ? "Starting…" : "Run now"}
      </button>
      {run.isError && (
        <span className="error" role="alert">
          {run.error instanceof ApiError ? run.error.message : "Could not start the run"}
        </span>
      )}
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

  return (
    <div className="page">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h1 className="page-title">Your AI trader</h1>
        <RunNowButton />
      </div>

      <section className="card" aria-label="Summary">
        <div className="summary">
          <div className="stat">
            <span className="label">Portfolio value</span>
            <span className="stat-value value-big" data-trend={t}>
              {money(p.portfolio_value)}
            </span>
          </div>
          <div className="stat">
            <span className="label">Profit / loss</span>
            <span className="stat-value" data-trend={t}>
              {signedMoney(p.pnl)}
            </span>
          </div>
          <div className="stat">
            <span className="label">Total return</span>
            <span className="stat-value" data-trend={t}>
              {pct(p.total_return_pct)}
            </span>
          </div>
          <div className="stat">
            <span className="label">Cash</span>
            <span className="stat-value">{money(p.cash)}</span>
          </div>
          <div className="stat">
            <span className="label">Model</span>
            <span className="stat-value" style={{ fontSize: 16 }}>
              {p.model_label}
            </span>
            <span className="dim" style={{ fontSize: 12 }}>
              Next run: {p.next_mode}
            </span>
          </div>
        </div>
      </section>

      <section className="card" aria-label="Portfolio value over time">
        <h2>Value</h2>
        <PortfolioChart points={p.time_series} />
      </section>

      <section className="card" aria-label="Holdings">
        <h2>Holdings</h2>
        <Heatmap holdings={p.holdings} />
        {p.prices_unavailable.length > 0 && (
          <p className="muted">No real price right now for {p.prices_unavailable.join(", ")}.</p>
        )}
      </section>

      <div className="grid-2">
        <section className="card" aria-label="Current strategy">
          <h2>Current strategy (v{p.strategy_version})</h2>
          <p className="panel-text">{p.strategy || "No strategy yet"}</p>
        </section>
        <section className="card" aria-label="Latest appraisal">
          <h2>Latest appraisal</h2>
          <p className="panel-text">{p.latest_appraisal || "The trader has not finished a run yet."}</p>
          <p className="dim" style={{ marginTop: 10 }}>
            Market data: {p.market.source === "massive" ? "live (Massive)" : "simulated"} ·{" "}
            {p.market.is_market_open ? "market open" : "market closed"}
          </p>
        </section>
      </div>

      <div className="grid-2">
        <section className="card" aria-label="Activity">
          <h2>Activity</h2>
          <ActivityLog rows={activity.data?.logs ?? []} />
        </section>
        <section className="card" aria-label="Recent trades">
          <h2>Recent trades</h2>
          <TradesList trades={trades.data ?? []} />
        </section>
      </div>
    </div>
  );
}

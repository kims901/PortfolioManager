import { Loading } from "../components/AuthGate";
import { localTime, money } from "../format";
import { useStrategy } from "../hooks";

export function Strategy() {
  const { data, isPending, isError, error } = useStrategy();
  if (isPending) return <Loading />;
  if (isError)
    return (
      <div className="page error" role="alert">
        {(error as Error).message}
      </div>
    );
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Strategy</h1>
          <p className="page-sub">Your trader writes and updates its own strategy from how its trades perform.</p>
        </div>
      </div>
      <section className="card">
        <div className="card-head">
          <h2>Current strategy</h2>
          <span className="pill" data-tone="accent">
            v{data.version}
          </span>
        </div>
        <p className="panel-text">{data.current || "No strategy yet"}</p>
      </section>
      <section className="card">
        <h2>How and why it changed</h2>
        {data.history.length === 0 ? (
          <p className="muted">No history yet.</p>
        ) : (
          <ol className="timeline" aria-label="Strategy versions, newest first">
            {data.history.map((v) => (
              <li key={v.version}>
                <div className="row">
                  <span className="timeline-version">Version {v.version}</span>
                  <span className="pill" data-tone={v.source === "user" ? undefined : "accent"}>
                    {v.source === "user" ? "Starting style" : "Changed by the trader"}
                  </span>
                  <span className="muted">{localTime(v.created_at)}</span>
                  {v.portfolio_value !== null && <span className="muted">Value then: {money(v.portfolio_value)}</span>}
                </div>
                <p>
                  <strong>Reason:</strong> {v.reason}
                </p>
                <details>
                  <summary>Strategy text</summary>
                  <p className="panel-text">{v.strategy}</p>
                </details>
              </li>
            ))}
          </ol>
        )}
      </section>
    </div>
  );
}

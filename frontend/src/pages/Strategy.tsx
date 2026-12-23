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
      <h1 className="page-title">Strategy</h1>
      <section className="card">
        <h2>Current strategy (v{data.version})</h2>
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
                  <strong>v{v.version}</strong>
                  <span className="muted">{localTime(v.created_at)}</span>
                  <span className="dim">{v.source === "user" ? "Starting style" : "Changed by the trader"}</span>
                  {v.portfolio_value !== null && <span className="dim">Value then: {money(v.portfolio_value)}</span>}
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

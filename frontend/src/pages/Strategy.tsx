import { useState } from "react";
import { ApiError, SERVER_UNREACHABLE, type StrategyVersion } from "../api";
import { Loading } from "../components/AuthGate";
import { localTime, money } from "../format";
import { useEditStrategy, useStrategy, useStyles } from "../hooks";

export const MAX_STRATEGY_CHARS = 4000;

const SOURCE_LABELS: Record<string, string> = {
  user: "Starting style",
  user_edit: "Edited by you",
  trader: "Changed by the trader",
};

function sourceLabel(v: StrategyVersion): string {
  return SOURCE_LABELS[v.source] ?? SOURCE_LABELS.trader;
}

// Lets the user rewrite the strategy, or start from one of the starting styles. Saving makes a
// new version; the trader follows it from the next run. The API refuses while a run works.
export function StrategyEditor({
  current,
  onDone,
}: {
  current: string;
  onDone: () => void;
}) {
  const [text, setText] = useState(current);
  const [note, setNote] = useState("");
  const styles = useStyles();
  const edit = useEditStrategy();
  const trimmed = text.trim();
  const unchanged = trimmed === current.trim();
  const error = edit.isError
    ? edit.error instanceof ApiError
      ? edit.error.message
      : SERVER_UNREACHABLE
    : null;

  function applyStyle(id: string) {
    const style = styles.data?.find((s) => s.id === id);
    if (style?.strategy) setText(style.strategy);
  }

  return (
    <form
      className="strategy-editor"
      onSubmit={(e) => {
        e.preventDefault();
        if (!trimmed || unchanged) return;
        edit.mutate(
          { strategy: trimmed, note: note.trim() },
          { onSuccess: onDone },
        );
      }}
    >
      {styles.data && styles.data.length > 0 && (
        <div className="field">
          <label htmlFor="strategy-style">Start from a style (optional)</label>
          <select
            id="strategy-style"
            defaultValue=""
            onChange={(e) => applyStyle(e.target.value)}
          >
            <option value="" disabled>
              Choose a style to fill in its text
            </option>
            {styles.data.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </select>
        </div>
      )}
      <div className="field">
        <label htmlFor="strategy-text">Strategy</label>
        <textarea
          id="strategy-text"
          rows={9}
          maxLength={MAX_STRATEGY_CHARS}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <span className="muted field-hint">
          {text.length} of {MAX_STRATEGY_CHARS} characters. Your trader follows
          this from its next run.
        </span>
      </div>
      <div className="field">
        <label htmlFor="strategy-note">Why you're changing it (optional)</label>
        <input
          id="strategy-note"
          maxLength={200}
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="row">
        <button
          type="submit"
          className="btn btn-primary"
          disabled={!trimmed || unchanged || edit.isPending}
        >
          {edit.isPending ? "Checking and saving…" : "Save strategy"}
        </button>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={onDone}
          disabled={edit.isPending}
        >
          Cancel
        </button>
      </div>
    </form>
  );
}

export function Strategy() {
  const { data, isPending, isError, error } = useStrategy();
  const [editing, setEditing] = useState(false);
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
          <p className="page-sub">
            Your trader updates its strategy from how its trades perform, and
            you can change it at any time.
          </p>
        </div>
      </div>
      <section className="card">
        <div className="card-head">
          <h2>Current strategy</h2>
          <div className="row">
            {!editing && data.version > 0 && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setEditing(true)}
              >
                Edit strategy
              </button>
            )}
            <span className="pill" data-tone="accent">
              v{data.version}
            </span>
          </div>
        </div>
        {editing ? (
          <StrategyEditor
            current={data.current}
            onDone={() => setEditing(false)}
          />
        ) : (
          <p className="panel-text">{data.current || "No strategy yet"}</p>
        )}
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
                  <span
                    className="pill"
                    data-tone={v.source === "trader" ? "accent" : undefined}
                  >
                    {sourceLabel(v)}
                  </span>
                  <span className="muted">{localTime(v.created_at)}</span>
                  {v.portfolio_value !== null && (
                    <span className="muted">
                      Value then: {money(v.portfolio_value)}
                    </span>
                  )}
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

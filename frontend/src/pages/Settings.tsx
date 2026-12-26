import { useClerk } from "@clerk/react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useApi } from "../api";
import { ModelOptions } from "../components/ModelOptions";
import { Loading } from "../components/AuthGate";
import { useSettings } from "../hooks";

function ConfirmAction({
  title,
  description,
  word,
  button,
  onConfirm,
  pending,
  error,
}: {
  title: string;
  description: string;
  word: string;
  button: string;
  onConfirm: () => void;
  pending: boolean;
  error: string | null;
}) {
  const [typed, setTyped] = useState("");
  const id = `confirm-${word.toLowerCase()}`;
  return (
    <section className="card">
      <h2>{title}</h2>
      <p className="muted">{description}</p>
      <div className="field">
        <label htmlFor={id}>Type {word} to confirm</label>
        <input
          id={id}
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
          autoComplete="off"
        />
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <button
        className="btn btn-danger"
        disabled={typed !== word || pending}
        onClick={onConfirm}
      >
        {pending ? "Working…" : button}
      </button>
    </section>
  );
}

export function Settings() {
  const api = useApi();
  const qc = useQueryClient();
  const clerk = useClerk();
  const settings = useSettings();
  const [pushKey, setPushKey] = useState("");
  const [saved, setSaved] = useState<string | null>(null);

  const saveSettings = useMutation({
    mutationFn: (body: {
      planner_model?: string;
      trader_model?: string;
      researcher_model?: string;
      pushover_user_key?: string;
    }) => api("/api/settings", { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: () => {
      setSaved("Saved.");
      void qc.invalidateQueries({ queryKey: ["settings"] });
      void qc.invalidateQueries({ queryKey: ["portfolio"] });
    },
  });
  const reset = useMutation({
    mutationFn: () =>
      api("/api/account/reset", {
        method: "POST",
        body: JSON.stringify({ confirm: "RESET" }),
      }),
    onSuccess: () => qc.invalidateQueries(),
  });
  const remove = useMutation({
    mutationFn: () =>
      api("/api/account", {
        method: "DELETE",
        body: JSON.stringify({ confirm: "DELETE" }),
      }),
    onSuccess: () => void clerk.signOut({ redirectUrl: "/" }),
  });

  if (settings.isPending) return <Loading />;
  if (settings.isError)
    return (
      <div className="page error" role="alert">
        {(settings.error as Error).message}
      </div>
    );
  const s = settings.data;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Settings</h1>
          <p className="page-sub">
            Notifications, model choice and your account.
          </p>
        </div>
      </div>
      <div className="grid-2">
        <section className="card">
          <h2>Notifications</h2>
          {!s.push_available && (
            <p className="muted">
              Push notifications are not enabled for this app.
            </p>
          )}
          <p className="muted">
            Your trader can send a short summary after each run through
            Pushover. Status:{" "}
            {s.pushover_configured ? "your user key is saved" : "not set up"}.
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              saveSettings.mutate({ pushover_user_key: pushKey.trim() });
            }}
          >
            <div className="field">
              <label htmlFor="pushover">Pushover user key</label>
              <input
                id="pushover"
                value={pushKey}
                onChange={(e) => setPushKey(e.target.value)}
                autoComplete="off"
                placeholder={
                  s.pushover_configured
                    ? "Saved (enter a new key to replace it)"
                    : "Your user key"
                }
              />
              <span className="hint">
                Leave empty and save to turn notifications off.
              </span>
            </div>
            <button
              className="btn"
              type="submit"
              disabled={saveSettings.isPending}
            >
              Save notifications
            </button>
          </form>
        </section>
        <section className="card">
          <h2>Models</h2>
          <p className="muted">
            Choose a model for each role when you click Run now. All of them run
            on Amazon Bedrock. Changes apply from the next run. Scheduled runs
            use the models on the Schedule page.
          </p>
          <div className="field">
            <label htmlFor="planner-model">Planner model</label>
            <select
              id="planner-model"
              value={s.planner_model}
              disabled={!s.use_many_models || saveSettings.isPending}
              onChange={(e) =>
                saveSettings.mutate({ planner_model: e.target.value })
              }
            >
              <ModelOptions models={s.models} />
            </select>
            <span className="hint">
              Reads your strategy and results, and decides what to research
              this run.
            </span>
          </div>
          <div className="field">
            <label htmlFor="trader-model">Trader model</label>
            <select
              id="trader-model"
              value={s.trader_model}
              disabled={!s.use_many_models || saveSettings.isPending}
              onChange={(e) =>
                saveSettings.mutate({ trader_model: e.target.value })
              }
            >
              <ModelOptions models={s.models} />
            </select>
            <span className="hint">
              Decides what to buy, sell or hold, and writes the rationale.
            </span>
          </div>
          <div className="field">
            <label htmlFor="researcher-model">Researcher model</label>
            <select
              id="researcher-model"
              value={s.researcher_model}
              disabled={!s.use_many_models || saveSettings.isPending}
              onChange={(e) =>
                saveSettings.mutate({ researcher_model: e.target.value })
              }
            >
              <ModelOptions models={s.models} />
            </select>
            <span className="hint">
              Searches the web and writes the research brief, including
              follow-up questions.
            </span>
          </div>
          {s.use_many_models && !s.is_premium && (
            <p className="dim">
              Models marked Premium are for premium users only.
            </p>
          )}
          {!s.use_many_models && (
            <p className="dim">
              This app runs on {s.models[0]?.label ?? s.trader_model} only. Turn
              on USE_MANY_MODELS to choose other models.
            </p>
          )}
        </section>
      </div>
      {saved && !saveSettings.isError && <p className="ok">{saved}</p>}
      {saveSettings.isError && (
        <p className="error" role="alert">
          {(saveSettings.error as Error).message}
        </p>
      )}
      <ConfirmAction
        title="Reset account"
        description="Clears all holdings, trades, history, strategy versions and research memory. You will pick a starting style and a starting amount again ($25,000 unless you change it). Your schedule stays as it is."
        word="RESET"
        button="Reset account"
        onConfirm={() => reset.mutate()}
        pending={reset.isPending}
        error={reset.isError ? (reset.error as Error).message : null}
      />
      <ConfirmAction
        title="Delete account"
        description="Permanently deletes your schedule, all of your data and memory, and your sign-in account. This cannot be undone."
        word="DELETE"
        button="Delete my account"
        onConfirm={() => remove.mutate()}
        pending={remove.isPending}
        error={remove.isError ? (remove.error as Error).message : null}
      />
    </div>
  );
}

import { useState } from "react";
import type { ModelChoice, Preset, Run, ScheduleConfig } from "../api";
import { ModelOptions } from "../components/ModelOptions";
import { Loading } from "../components/AuthGate";
import { localTime } from "../format";
import { useDeleteSchedule, useRuns, useSaveSchedule, useSchedule } from "../hooks";
import { RunNowButton } from "./Home";

const MIN_MINUTES = 15;
const CUSTOM = "custom";
const ADVANCED = "advanced";
export const PREMIUM_NOTE = "Scheduled runs are for Premium clients. Run now works for everyone.";
export const SCHEDULE_NEEDS_PREMIUM = "Only Premium clients can set the schedule.";
// New schedules start at once a day: every run pays for Bedrock model and Tavily calls.
const DEFAULT_PRESET = "daily_open";

function timezones(): string[] {
  const intl = Intl as unknown as { supportedValuesOf?: (key: string) => string[] };
  const zones = intl.supportedValuesOf?.("timeZone") ?? [];
  return zones.length ? zones : ["America/New_York", "America/Chicago", "America/Los_Angeles", "Europe/London", "UTC"];
}

export function validateSchedule(cfg: ScheduleConfig): string | null {
  if (cfg.kind === "interval") {
    if (!cfg.minutes || !Number.isInteger(cfg.minutes) || cfg.minutes < MIN_MINUTES)
      return `Runs must be at least ${MIN_MINUTES} minutes apart.`;
    if (cfg.minutes > 7 * 24 * 60) return "Use an interval of at most 7 days.";
  } else {
    const fields = (cfg.cron ?? "").trim().split(/\s+/);
    if (fields.length !== 6) return "Use 6 fields: minute hour day-of-month month day-of-week year.";
    if (fields[2] !== "?" && fields[4] !== "?") return "Put ? in either day-of-month or day-of-week.";
  }
  return null;
}

function presetFor(cfg: ScheduleConfig | null, presets: Preset[]): string {
  if (!cfg) return presets.some((p) => p.id === DEFAULT_PRESET) ? DEFAULT_PRESET : (presets[0]?.id ?? CUSTOM);
  const match = presets.find((p) =>
    p.kind === "interval" ? cfg.kind === "interval" && cfg.minutes === p.minutes : cfg.kind === "cron" && cfg.cron === p.cron,
  );
  if (match) return match.id;
  return cfg.kind === "interval" ? CUSTOM : ADVANCED;
}

export function ScheduleForm({
  initial,
  presets,
  defaultMinutes,
  onSave,
  saving,
  serverError,
  models = [],
  plannerModel,
  traderModel,
  researcherModel,
  isPremium = false,
}: {
  initial: ScheduleConfig | null;
  presets: Preset[];
  defaultMinutes: number;
  onSave: (cfg: ScheduleConfig) => void;
  saving?: boolean;
  serverError?: string | null;
  models?: ModelChoice[];
  plannerModel?: string;
  traderModel?: string;
  researcherModel?: string;
  isPremium?: boolean;
}) {
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [preset, setPreset] = useState(presetFor(initial, presets));
  const [minutes, setMinutes] = useState(initial?.minutes ?? defaultMinutes);
  const [cron, setCron] = useState(initial?.cron ?? "0 10-15 ? * MON-FRI *");
  const [timezone, setTimezone] = useState(initial?.timezone ?? "America/New_York");
  const [error, setError] = useState<string | null>(null);
  const [planner, setPlanner] = useState(plannerModel ?? "");
  const [trader, setTrader] = useState(traderModel ?? "");
  const [researcher, setResearcher] = useState(researcherModel ?? "");

  function build(): ScheduleConfig {
    const chosen = models.length
      ? { planner_model: planner || null, trader_model: trader || null, researcher_model: researcher || null }
      : {};
    const p = presets.find((x) => x.id === preset);
    if (p) return { enabled, kind: p.kind, minutes: p.minutes ?? null, cron: p.cron ?? null, timezone, ...chosen };
    if (preset === CUSTOM)
      return { enabled, kind: "interval", minutes: Number(minutes), cron: null, timezone, ...chosen };
    return { enabled, kind: "cron", minutes: null, cron: cron.trim(), timezone, ...chosen };
  }

  function submit(e: React.FormEvent) {
    e.preventDefault();
    // The button stays enabled for everyone; a standard user learns why on click. The API checks too.
    if (!isPremium) {
      setError(SCHEDULE_NEEDS_PREMIUM);
      return;
    }
    const cfg = build();
    const problem = validateSchedule(cfg);
    setError(problem);
    if (!problem) onSave(cfg);
  }

  return (
    <form onSubmit={submit} aria-label="Schedule settings" noValidate>
      <div className="field">
        <label>
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Schedule is on
        </label>
        <span className="hint">Turn this off to pause runs without losing your settings.</span>
      </div>
      <div className="field">
        <label htmlFor="preset">How often</label>
        <select id="preset" value={preset} onChange={(e) => setPreset(e.target.value)}>
          {presets.map((p) => (
            <option key={p.id} value={p.id}>
              {p.label}
            </option>
          ))}
          <option value={CUSTOM}>Custom interval</option>
          <option value={ADVANCED}>Advanced (cron)</option>
        </select>
        <span className="hint">Each run uses paid AI model and Tavily calls, so fewer runs cost less.</span>
      </div>
      {preset === CUSTOM && (
        <div className="field">
          <label htmlFor="minutes">Minutes between runs</label>
          <input
            id="minutes"
            type="number"
            min={MIN_MINUTES}
            step={1}
            value={minutes}
            onChange={(e) => setMinutes(Number(e.target.value))}
          />
          <span className="hint">At least {MIN_MINUTES} minutes.</span>
        </div>
      )}
      {preset === ADVANCED && (
        <div className="field">
          <label htmlFor="cron">Cron expression (EventBridge format)</label>
          <input id="cron" value={cron} onChange={(e) => setCron(e.target.value)} spellCheck={false} />
          <span className="hint">
            Six fields: minute hour day-of-month month day-of-week year. Example: 0 10-15 ? * MON-FRI *
          </span>
        </div>
      )}
      <div className="field">
        <label htmlFor="tz">Time zone</label>
        <select id="tz" value={timezone} onChange={(e) => setTimezone(e.target.value)}>
          {timezones().map((z) => (
            <option key={z} value={z}>
              {z}
            </option>
          ))}
        </select>
      </div>
      {models.length > 1 && (
        <>
          <div className="field">
            <label htmlFor="schedule-planner-model">Planner model for scheduled runs</label>
            <select id="schedule-planner-model" value={planner} onChange={(e) => setPlanner(e.target.value)}>
              <ModelOptions models={models} />
            </select>
          </div>
          <div className="field">
            <label htmlFor="schedule-trader-model">Trader model for scheduled runs</label>
            <select id="schedule-trader-model" value={trader} onChange={(e) => setTrader(e.target.value)}>
              <ModelOptions models={models} />
            </select>
          </div>
          <div className="field">
            <label htmlFor="schedule-researcher-model">Researcher model for scheduled runs</label>
            <select id="schedule-researcher-model" value={researcher} onChange={(e) => setResearcher(e.target.value)}>
              <ModelOptions models={models} />
            </select>
          </div>
        </>
      )}
      {(error || serverError) && (
        <p className="error" role="alert">
          {error || serverError}
        </p>
      )}
      <button className="btn btn-primary" type="submit" disabled={saving}>
        {saving ? "Saving…" : "Save schedule"}
      </button>
    </form>
  );
}

const STATUS_LABELS: Record<string, [string, string]> = {
  succeeded: ["Succeeded", "up"],
  running: ["Running", "accent"],
  queued: ["Queued", "accent"],
  failed: ["Failed", "down"],
  research_failed: ["Research failed", "down"],
  skipped_market_closed: ["Skipped, market closed", ""],
  skipped_locked: ["Skipped, run in progress", ""],
  skipped_limit: ["Skipped, daily limit", "warn"],
  skipped_not_premium: ["Skipped, needs Premium", "warn"],
  skipped_not_ready: ["Skipped, pick a style first", ""],
  cancelled: ["Cancelled", "warn"],
};

function StatusPill({ status }: { status: string }) {
  const [label, tone] = STATUS_LABELS[status] ?? [status.replace(/_/g, " "), ""];
  return (
    <span className="pill" data-tone={tone || undefined}>
      {label}
    </span>
  );
}

function titleCase(s: string | null | undefined): string {
  if (!s) return "";
  const t = s.replace(/_/g, " ");
  return t.charAt(0).toUpperCase() + t.slice(1);
}

function RunRow({ run }: { run: Run }) {
  return (
    <tr>
      <td>{localTime(run.created_at)}</td>
      <td>{titleCase(run.trigger)}</td>
      <td>{titleCase(run.mode)}</td>
      <td>
        <StatusPill status={run.status} />
        {run.error ? <div className="error">{run.error}</div> : null}
      </td>
      <td>{run.trades ?? 0}</td>
      <td>
        {run.brief ? (
          <details>
            <summary>Research brief</summary>
            <p>{run.brief.summary}</p>
            <ul>
              {run.brief.findings.map((f, i) => (
                <li key={i}>{f.claim}</li>
              ))}
            </ul>
            {run.brief.sources.length > 0 && (
              <ol start={0}>
                {run.brief.sources.map((s, i) => (
                  <li key={i}>
                    <a href={s.url} target="_blank" rel="noopener noreferrer nofollow">
                      {s.title}
                    </a>{" "}
                    <span className="dim">({s.date})</span>
                  </li>
                ))}
              </ol>
            )}
          </details>
        ) : (
          <span className="dim">none</span>
        )}
        {run.appraisal && <p className="muted">{run.appraisal}</p>}
      </td>
    </tr>
  );
}

export function Schedule() {
  const schedule = useSchedule();
  const save = useSaveSchedule();
  const remove = useDeleteSchedule();
  const runs = useRuns();

  if (schedule.isPending) return <Loading />;
  if (schedule.isError)
    return (
      <div className="page error" role="alert">
        {(schedule.error as Error).message}
      </div>
    );
  const s = schedule.data;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Schedule</h1>
          {!s.is_premium && <p className="premium-note">{PREMIUM_NOTE}</p>}
          <p className="page-sub">Choose when your trader runs, and review every past run.</p>
        </div>
        <RunNowButton />
      </div>
      <div className="grid-2">
        <section className="card">
          <h2>When your trader runs</h2>
          <ScheduleForm
            key={s.config?.updated_at ?? "new"}
            initial={s.config}
            presets={s.presets}
            defaultMinutes={s.default_minutes}
            onSave={(cfg) => save.mutate(cfg)}
            models={s.models}
            plannerModel={s.planner_model}
            traderModel={s.trader_model}
            researcherModel={s.researcher_model}
            isPremium={s.is_premium}
            saving={save.isPending}
            serverError={save.isError ? (save.error as Error).message : null}
          />
          {s.config && (
            <div className="row" style={{ marginTop: 12 }}>
              <button className="btn btn-danger" onClick={() => remove.mutate()} disabled={remove.isPending}>
                Delete schedule
              </button>
            </div>
          )}
        </section>
        <section className="card">
          <h2>Status</h2>
          <dl className="status-list">
            <div>
              <dt>Schedule</dt>
              <dd>
                {s.config ? (
                  <span className="pill" data-tone={s.config.enabled ? "up" : undefined}>
                    {s.config.enabled ? "On" : "Paused"}
                  </span>
                ) : (
                  "Not set"
                )}
              </dd>
            </div>
            <div>
              <dt>Next run</dt>
              <dd>{s.next_run ? localTime(s.next_run) : "none"}</dd>
            </div>
            <div>
              <dt>Agent runs today</dt>
              <dd>
                {s.runs_today} of {s.daily_cap}
              </dd>
            </div>
          </dl>
          {!s.config && <p className="muted">No schedule yet. Runs happen only when you click Run now.</p>}
          <p className="dim" style={{ marginTop: 16 }}>When the market is closed, scheduled runs are skipped unless the app is set to run anyway.</p>
        </section>
      </div>
      <section className="card">
        <h2>Run history</h2>
        {runs.isPending ? (
          <p role="status">Loading…</p>
        ) : runs.data && runs.data.length > 0 ? (
          <div className="table-wrap">
            <table className="runs">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Trigger</th>
                  <th>Mode</th>
                  <th>Status</th>
                  <th>Trades</th>
                  <th>Research and appraisal</th>
                </tr>
              </thead>
              <tbody>
                {runs.data.map((r) => (
                  <RunRow key={r.run_id} run={r} />
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="muted">No runs yet.</p>
        )}
      </section>
    </div>
  );
}

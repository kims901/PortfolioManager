import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { useApi, type StyleOption } from "../api";
import { SiteFooter } from "../components/Footer";
import { Brand, Icon } from "../components/Icons";
import { SimulatedBanner } from "../components/Layout";
import { ThemeToggle } from "../components/ThemeToggle";

const STYLE_ICONS: Record<string, (s?: number) => ReactNode> = {
  patience: Icon.layers,
  bold: Icon.globe,
  systematic: Icon.grid,
  crypto: Icon.coin,
};

export const DEFAULT_STARTING_CASH = 25_000;
export const MIN_STARTING_CASH = 1_000;
export const MAX_STARTING_CASH = 1_000_000;

// Whole dollars only; commas and a leading $ are fine. Returns the amount, or a message.
export function parseStartingCash(raw: string): number | string {
  const cleaned = raw.replace(/[$,\s]/g, "");
  if (!/^\d+$/.test(cleaned)) return "Enter a whole dollar amount, like 25,000.";
  const amount = Number(cleaned);
  if (amount < MIN_STARTING_CASH || amount > MAX_STARTING_CASH)
    return `Choose a starting amount between $${MIN_STARTING_CASH.toLocaleString("en-US")} and $${MAX_STARTING_CASH.toLocaleString("en-US")}.`;
  return amount;
}

export function StylePicker() {
  const api = useApi();
  const qc = useQueryClient();
  const styles = useQuery({ queryKey: ["styles"], queryFn: () => api<StyleOption[]>("/api/styles") });
  const [choice, setChoice] = useState<string | null>(null);
  const [cash, setCash] = useState(DEFAULT_STARTING_CASH.toLocaleString("en-US"));
  const [cashError, setCashError] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (body: { style: string; starting_cash: number }) =>
      api("/api/onboarding", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => qc.invalidateQueries(),
  });

  return (
    <div className="public">
      <SimulatedBanner />
      <header className="public-top">
        <span className="brand-block">
          <Brand />
        </span>
        <ThemeToggle />
      </header>
      <div className="landing landing-narrow">
        <h1>Pick a starting style</h1>
        <p className="lead" style={{ fontSize: 16 }}>
          Your AI trader starts with the simulated money you choose below ($25,000 unless you change it) and this
          style. After today, the trader updates its
          strategy from how its trades actually perform, and you can change it yourself at any time on the Strategy page.
        </p>
        {styles.isPending && <p role="status">Loading styles…</p>}
        <div className="style-grid" role="group" aria-label="Starting styles">
          {styles.data?.map((s) => (
            <button key={s.id} className="style-option" aria-pressed={choice === s.id} onClick={() => setChoice(s.id)}>
              <span className="style-check" aria-hidden="true" />
              <span className="style-icon">{(STYLE_ICONS[s.id] ?? Icon.trend)(20)}</span>
              <strong>{s.label}</strong>
              <span className="muted">{s.summary}</span>
            </button>
          ))}
        </div>
        <div className="field starting-cash">
          <label htmlFor="starting-cash">Starting amount (simulated dollars)</label>
          <input
            id="starting-cash"
            inputMode="numeric"
            value={cash}
            onChange={(e) => {
              setCash(e.target.value);
              setCashError(null);
            }}
            aria-describedby="starting-cash-hint"
          />
          <span id="starting-cash-hint" className="hint">
            From $1,000 to $1,000,000. Profit and loss count from this amount. To change it later, reset the account
            in Settings.
          </span>
        </div>
        {cashError && (
          <p className="error" role="alert">
            {cashError}
          </p>
        )}
        {save.isError && (
          <p className="error" role="alert">
            {(save.error as Error).message}
          </p>
        )}
        <div className="row">
          <button
            className="btn btn-primary btn-lg"
            disabled={!choice || save.isPending}
            onClick={() => {
              if (!choice) return;
              const amount = parseStartingCash(cash);
              if (typeof amount === "string") {
                setCashError(amount);
                return;
              }
              save.mutate({ style: choice, starting_cash: amount });
            }}
          >
            {save.isPending ? "Saving…" : "Start trading (simulated)"}
          </button>
        </div>
      </div>
      <SiteFooter compact />
    </div>
  );
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { useApi, type StyleOption } from "../api";
import { SiteFooter } from "../components/Footer";
import { Brand, Icon } from "../components/Icons";
import { SimulatedBanner } from "../components/Layout";

const STYLE_ICONS: Record<string, (s?: number) => ReactNode> = {
  patience: Icon.layers,
  bold: Icon.globe,
  systematic: Icon.grid,
  crypto: Icon.coin,
};

export function StylePicker() {
  const api = useApi();
  const qc = useQueryClient();
  const styles = useQuery({
    queryKey: ["styles"],
    queryFn: () => api<StyleOption[]>("/api/styles"),
  });
  const [choice, setChoice] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (style: string) =>
      api("/api/onboarding", {
        method: "POST",
        body: JSON.stringify({ style }),
      }),
    onSuccess: () => qc.invalidateQueries(),
  });

  return (
    <div className="public">
      <SimulatedBanner />
      <header className="public-top">
        <span className="brand-block">
          <Brand />
        </span>
      </header>
      <div className="landing landing-narrow">
        <h1>Pick a starting style</h1>
        <p className="lead" style={{ fontSize: 16 }}>
          Your AI trader starts with $10,000 of simulated money and this style.
          After today, the trader updates its strategy from how its trades
          actually perform, and you can change it yourself at any time on the
          Strategy page.
        </p>
        {styles.isPending && <p role="status">Loading styles…</p>}
        <div className="style-grid" role="group" aria-label="Starting styles">
          {styles.data?.map((s) => (
            <button
              key={s.id}
              className="style-option"
              aria-pressed={choice === s.id}
              onClick={() => setChoice(s.id)}
            >
              <span className="style-check" aria-hidden="true" />
              <span className="style-icon">
                {(STYLE_ICONS[s.id] ?? Icon.trend)(20)}
              </span>
              <strong>{s.label}</strong>
              <span className="muted">{s.summary}</span>
            </button>
          ))}
        </div>
        {save.isError && (
          <p className="error" role="alert">
            {(save.error as Error).message}
          </p>
        )}
        <div className="row">
          <button
            className="btn btn-primary btn-lg"
            disabled={!choice || save.isPending}
            onClick={() => choice && save.mutate(choice)}
          >
            {save.isPending ? "Saving…" : "Start trading (simulated)"}
          </button>
        </div>
      </div>
      <SiteFooter compact />
    </div>
  );
}

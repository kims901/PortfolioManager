import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useApi, type StyleOption } from "../api";
import { SimulatedBanner } from "../components/Layout";

export function StylePicker() {
  const api = useApi();
  const qc = useQueryClient();
  const styles = useQuery({ queryKey: ["styles"], queryFn: () => api<StyleOption[]>("/api/styles") });
  const [choice, setChoice] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (style: string) => api("/api/onboarding", { method: "POST", body: JSON.stringify({ style }) }),
    onSuccess: () => qc.invalidateQueries(),
  });

  return (
    <>
      <SimulatedBanner />
      <div className="landing">
        <h1>Pick a starting style</h1>
        <p className="muted">
          Your AI trader starts with $10,000 of simulated money and this style. After today, only the trader changes its
          strategy, based on how its trades actually perform. You can reset the account later to pick again.
        </p>
        {styles.isPending && <p role="status">Loading styles…</p>}
        <div className="style-grid" role="group" aria-label="Starting styles">
          {styles.data?.map((s) => (
            <button key={s.id} className="style-option" aria-pressed={choice === s.id} onClick={() => setChoice(s.id)}>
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
          <button className="btn btn-primary" disabled={!choice || save.isPending} onClick={() => choice && save.mutate(choice)}>
            {save.isPending ? "Saving…" : "Start trading (simulated)"}
          </button>
        </div>
      </div>
    </>
  );
}

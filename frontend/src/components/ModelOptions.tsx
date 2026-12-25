import { Fragment } from "react";
import type { ModelChoice } from "../api";

/**
 * The model choices for a <select>, grouped by provider in the order the API lists them.
 * A model this user can't pick here stays visible but disabled, marked "Premium" when that is why.
 */
export function ModelOptions({ models }: { models: ModelChoice[] }) {
  const groups: { provider: string; models: ModelChoice[] }[] = [];
  for (const m of models) {
    const provider = m.provider ?? "";
    const last = groups[groups.length - 1];
    if (last && last.provider === provider) last.models.push(m);
    else groups.push({ provider, models: [m] });
  }
  return (
    <>
      {groups.map((g) => {
        const options = g.models.map((m) => {
          const locked = m.allowed === false;
          const note = locked ? (m.premium_only ? " (Premium)" : " (not available)") : "";
          return (
            <option key={m.id} value={m.id} disabled={locked}>
              {m.label}
              {note}
            </option>
          );
        });
        return g.provider ? (
          <optgroup key={g.provider} label={g.provider}>
            {options}
          </optgroup>
        ) : (
          <Fragment key="other">{options}</Fragment>
        );
      })}
    </>
  );
}

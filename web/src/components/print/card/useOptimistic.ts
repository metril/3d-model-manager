import { useEffect, useState } from "react";

export const REVERT_MS = 10_000;

/** Optimistic value: shown until the reported value matches or 10 s pass. */
export function useOptimistic(reported: number | null | undefined) {
  const [pending, setPending] = useState<number | null>(null);
  // Matched by the report: drop the optimistic value (adjusted during render).
  const matched = pending != null && reported != null && Math.round(reported) === pending;
  if (matched) setPending(null);
  // Keyed on `pending` alone: status polls changing `reported` must not
  // keep restarting the revert timer (it would then never fire).
  useEffect(() => {
    if (pending == null) return;
    const t = setTimeout(() => setPending(null), REVERT_MS);
    return () => clearTimeout(t);
  }, [pending]);
  const shown = matched ? null : pending;
  return [shown ?? reported ?? null, setPending, shown != null] as const;
}

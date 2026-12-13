import type { QueryClient } from "@tanstack/react-query";

/** Everything a print run's rating, result, cost or existence feeds into. */
const RUN_KEYS = [["archives"], ["prints"], ["printers", "overview"], ["stats"], ["models"]] as const;

/** One refresh after any run/archive change, so no list or counter goes stale. */
export function invalidateRunData(qc: QueryClient): void {
  for (const queryKey of RUN_KEYS) void qc.invalidateQueries({ queryKey });
}

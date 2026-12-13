import type { QueryClient } from "@tanstack/react-query";

/** Everything a print run's rating, result, cost or existence feeds into. */
const RUN_KEYS = [["archives"], ["prints"], ["printers", "overview"], ["stats"], ["models"], ["projects"]] as const;

/** One refresh after any run/archive change, so no list or counter goes stale. Returned so a
 * mutation can stay pending until the lists have refetched. */
export function invalidateRunData(qc: QueryClient): Promise<unknown> {
  return Promise.all(RUN_KEYS.map((queryKey) => qc.invalidateQueries({ queryKey })));
}

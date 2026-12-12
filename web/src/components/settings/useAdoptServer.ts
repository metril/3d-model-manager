import { useState } from "react";

/**
 * Keep a form draft in step with the server value while the user has not edited it: when `server`
 * changes (another tab, or the Schedules page, saved the same setting) an untouched draft adopts
 * the new value; an edited draft is never overwritten. Render-time, no effect.
 */
export function useAdoptServer<T>(server: T, draft: T, setDraft: (v: T) => void) {
  const [prev, setPrev] = useState(server);
  if (!Object.is(prev, server)) {
    setPrev(server);
    if (Object.is(draft, prev)) setDraft(server);
  }
}

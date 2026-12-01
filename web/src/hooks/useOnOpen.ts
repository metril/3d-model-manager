import { useState } from "react";

/**
 * Run `reset` during render on each closed -> open transition (and the
 * optional `onClose` on each open -> closed one) -- React's "adjust state while
 * rendering" pattern -- instead of a setState-in-effect, so a dialog's form
 * state is re-seeded without an extra committed render. Keep external side
 * effects (e.g. `mutation.reset()`) in an effect instead.
 */
export function useOnOpen(open: boolean, reset: () => void, onClose?: () => void) {
  const [prev, setPrev] = useState(false);
  if (open !== prev) {
    setPrev(open);
    if (open) reset();
    else onClose?.();
  }
}

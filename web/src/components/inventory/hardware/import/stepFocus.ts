import { useEffect, useRef } from "react";

/** A new step takes the control that had the focus with it, and the dialog
 * catches it: hand it to the step's `target`, so that Tab goes on from there. */
export function useStepFocus<T extends HTMLElement>(step: string, target?: string) {
  const ref = useRef<T>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    // The element's own document: the dialog may be in a popped out window.
    const { activeElement, body } = el.ownerDocument;
    if (activeElement && activeElement !== body && activeElement !== el.closest('[role="dialog"]')) return;
    (target ? el.querySelector<HTMLElement>(target) : el)?.focus();
  }, [step, target]);
  return ref;
}

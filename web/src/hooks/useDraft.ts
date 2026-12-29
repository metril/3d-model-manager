import { useEffect, useRef, useState } from "react";

/** A field that writes to the address a moment after typing stops; last: whether something typed is not there yet. */
export function useDraft(value: string | undefined, commit: (value: string | undefined) => void) {
  const [state, setState] = useState({ draft: value ?? "", seen: value, sent: value });
  // Changed from outside (back, a link): show that; our own echo is left alone.
  if (state.seen !== value) setState({ draft: state.sent === value ? state.draft : (value ?? ""), seen: value, sent: value });
  const timer = useRef<number | undefined>(undefined);
  const sentRef = useRef(value);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  // What was still waiting to be written would undo a change from outside.
  useEffect(() => {
    if (value === sentRef.current) return;
    sentRef.current = value;
    window.clearTimeout(timer.current);
  }, [value]);
  const set = (draft: string) => {
    const sent = draft.trim() || undefined;
    setState((old) => ({ ...old, draft }));
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      sentRef.current = sent;
      setState((old) => ({ ...old, sent }));
      commit(sent);
    }, 300);
  };
  return [state.draft, set, (state.draft.trim() || undefined) !== value] as const;
}

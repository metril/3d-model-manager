import { useEffect, useState } from "react";

/** `[mounted, session]`: `mounted` is true while `open`, and for `closeMs`
 * after it turns false so the close animation can finish. `session` bumps on
 * every closed -> open transition; use it as a React `key` so a reopen inside
 * the close window still starts from fresh state. Dialogs mount their
 * (query-heavy) body only while mounted, so closed per-card instances cost
 * nothing. */
export function useMountedWhileOpen(open: boolean, closeMs = 200): readonly [boolean, number] {
  const [mounted, setMounted] = useState(open);
  const [session, setSession] = useState(open ? 1 : 0);
  const [wasOpen, setWasOpen] = useState(open);
  // Adjust state while rendering (not in an effect) so the bump lands in the same commit.
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) setSession((n) => n + 1);
  }
  if (open && !mounted) setMounted(true);
  useEffect(() => {
    if (open) return;
    const id = setTimeout(() => setMounted(false), closeMs);
    return () => clearTimeout(id);
  }, [open, closeMs]);
  return [open || mounted, session] as const;
}

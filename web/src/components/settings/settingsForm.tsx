import { useCallback, useMemo, useRef, useState, type ReactNode } from "react";

import { FormContext, SectionContext, type SettingsFormEntry } from "@/components/settings/settingsFormCore";

/**
 * Page-level save for the Settings page's simple value cards. A card calls
 * `useSettingsFormEntry` with its unsaved-change count, a `save` and a `discard`; the page shows
 * ONE `SaveBar` (and per-section counts) for all of them. Outside a provider (a card rendered
 * alone) the hook reports `managed: false` and the card keeps its own Save button, so each
 * card's API logic is untouched. Action-based cards (API keys, users, OIDC, backups, accounts)
 * never register.
 */

export function SettingsSection({ id, children }: { id: string; children: ReactNode }) {
  return <SectionContext.Provider value={id}>{children}</SectionContext.Provider>;
}

export function SettingsFormProvider({ children }: { children: ReactNode }) {
  const entries = useRef(new Map<string, SettingsFormEntry>());
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [saving, setSaving] = useState(false);

  const recount = useCallback(() => {
    const next: Record<string, number> = {};
    for (const e of entries.current.values()) if (e.count > 0) next[e.section] = (next[e.section] ?? 0) + e.count;
    setCounts((prev) => {
      const same = Object.keys(next).length === Object.keys(prev).length && Object.keys(next).every((k) => prev[k] === next[k]);
      return same ? prev : next;
    });
  }, []);

  const register = useCallback(
    (id: string, entry: SettingsFormEntry) => {
      entries.current.set(id, entry);
      recount();
    },
    [recount],
  );
  const unregister = useCallback(
    (id: string) => {
      entries.current.delete(id);
      recount();
    },
    [recount],
  );

  const saveAll = useCallback(async () => {
    setSaving(true);
    try {
      for (const e of [...entries.current.values()]) {
        if (e.count > 0) {
          try {
            await e.save();
          } catch {
            // the card shows its own mutation error; keep saving the others
          }
        }
      }
    } finally {
      setSaving(false);
    }
  }, []);
  const discardAll = useCallback(() => {
    for (const e of entries.current.values()) if (e.count > 0) e.discard();
  }, []);

  const total = Object.values(counts).reduce((n, c) => n + c, 0);
  const value = useMemo(
    () => ({ counts, total, saving, saveAll, discardAll, register, unregister }),
    [counts, total, saving, saveAll, discardAll, register, unregister],
  );
  return <FormContext.Provider value={value}>{children}</FormContext.Provider>;
}

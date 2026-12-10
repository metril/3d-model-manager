/**
 * Page-level save for the Settings page's simple value cards. A card calls
 * `useSettingsFormEntry` with its unsaved-change count, a `save` and a `discard`; the page shows
 * ONE `SaveBar` (and per-section counts) for all of them. Outside a provider (a card rendered
 * alone) the hook reports `managed: false` and the card keeps its own Save button, so each
 * card's API logic is untouched. Action-based cards (API keys, users, OIDC, backups, accounts)
 * never register.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

interface Entry {
  section: string;
  count: number;
  save: () => unknown;
  discard: () => void;
}

interface SettingsFormApi {
  /** Unsaved changes per section id. */
  counts: Record<string, number>;
  total: number;
  saving: boolean;
  saveAll: () => Promise<void>;
  discardAll: () => void;
  register: (id: string, entry: Entry) => void;
  unregister: (id: string) => void;
}

const FormContext = createContext<SettingsFormApi | null>(null);
const SectionContext = createContext<string>("general");

export function SettingsSection({ id, children }: { id: string; children: ReactNode }) {
  return <SectionContext.Provider value={id}>{children}</SectionContext.Provider>;
}

export function SettingsFormProvider({ children }: { children: ReactNode }) {
  const entries = useRef(new Map<string, Entry>());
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
    (id: string, entry: Entry) => {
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

export function useSettingsFormState(): SettingsFormApi | null {
  return useContext(FormContext);
}

/**
 * Registers a card with the page-level save. Returns `managed`: true when a provider owns the
 * save (hide the card's own Save button), false when the card stands alone.
 */
export function useSettingsFormEntry(
  id: string,
  entry: { count: number; save: () => unknown; discard: () => void },
): { managed: boolean } {
  const form = useContext(FormContext);
  const section = useContext(SectionContext);
  const latest = useRef(entry);
  useEffect(() => {
    latest.current = entry;
  });
  const register = form?.register;
  const unregister = form?.unregister;
  useEffect(() => {
    register?.(id, {
      section,
      count: entry.count,
      save: () => latest.current.save(),
      discard: () => latest.current.discard(),
    });
  }, [register, id, section, entry.count]);
  useEffect(() => () => unregister?.(id), [unregister, id]);
  return { managed: form !== null };
}

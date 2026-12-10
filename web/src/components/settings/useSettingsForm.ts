import { useContext, useEffect, useRef } from "react";

import { FormContext, SectionContext, type SettingsFormApi } from "@/components/settings/settingsFormCore";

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

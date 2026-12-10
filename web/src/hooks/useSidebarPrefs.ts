import { useCallback, useState } from "react";

export const SIDEBAR_MIN_REM = 11;
export const SIDEBAR_MAX_REM = 20;
const DEFAULT_REM = 14;

interface Prefs {
  collapsed: boolean;
  rem: number;
}

const clampRem = (rem: number) => Math.min(SIDEBAR_MAX_REM, Math.max(SIDEBAR_MIN_REM, rem));

function readPrefs(key: string, defaultCollapsed: boolean): Prefs {
  try {
    const raw = JSON.parse(localStorage.getItem(key) ?? "null") as Partial<Prefs> | null;
    return {
      collapsed: typeof raw?.collapsed === "boolean" ? raw.collapsed : defaultCollapsed,
      rem: typeof raw?.rem === "number" ? clampRem(raw.rem) : DEFAULT_REM,
    };
  } catch {
    return { collapsed: defaultCollapsed, rem: DEFAULT_REM };
  }
}

export interface SidebarPrefs {
  collapsed: boolean;
  /** Expanded width in rem, clamped to 11-20. */
  rem: number;
  setCollapsed: (collapsed: boolean) => void;
  setRem: (rem: number) => void;
}

/** Collapsed/width state for `FilterSidebar`, persisted under `storageKey` (include the user id
 * in the key to scope it per user). `defaultCollapsed` only applies until the user first toggles. */
export function useSidebarPrefs(storageKey: string, defaultCollapsed = false): SidebarPrefs {
  const [prefs, setPrefs] = useState<Prefs>(() => readPrefs(storageKey, defaultCollapsed));
  const update = useCallback(
    (patch: Partial<Prefs>) => {
      setPrefs((prev) => {
        const next = { ...prev, ...patch };
        try {
          localStorage.setItem(storageKey, JSON.stringify(next));
        } catch {
          /* storage blocked: the choice just doesn't persist */
        }
        return next;
      });
    },
    [storageKey],
  );
  const setCollapsed = useCallback((collapsed: boolean) => update({ collapsed }), [update]);
  const setRem = useCallback((rem: number) => update({ rem: clampRem(rem) }), [update]);
  return { collapsed: prefs.collapsed, rem: prefs.rem, setCollapsed, setRem };
}

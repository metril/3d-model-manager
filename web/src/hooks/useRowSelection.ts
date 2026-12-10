import { useCallback, useMemo, useState } from "react";

/** Keyed multi-select state shared by lists (explorer files/folders, library rows). Keys are
 * opaque strings so one container can mix kinds (`file:1`, `folder:a/b`). */
export interface RowSelection {
  keys: ReadonlySet<string>;
  has: (key: string) => boolean;
  toggle: (key: string, on: boolean) => void;
  /** Sets every key on or off in one update. */
  toggleMany: (keys: readonly string[], on: boolean) => void;
  /** Drops every selected key not in `visible` (no-op if nothing to drop). */
  retain: (visible: ReadonlySet<string>) => void;
  clear: () => void;
}

export function useRowSelection(): RowSelection {
  const [keys, setKeys] = useState<ReadonlySet<string>>(new Set());
  const toggle = useCallback((key: string, on: boolean) => {
    setKeys((prev) => {
      const next = new Set(prev);
      if (on) next.add(key);
      else next.delete(key);
      return next;
    });
  }, []);
  const toggleMany = useCallback((many: readonly string[], on: boolean) => {
    setKeys((prev) => {
      const next = new Set(prev);
      for (const key of many) {
        if (on) next.add(key);
        else next.delete(key);
      }
      return next;
    });
  }, []);
  const retain = useCallback((visible: ReadonlySet<string>) => {
    setKeys((prev) => {
      const next = new Set([...prev].filter((key) => visible.has(key)));
      return next.size === prev.size ? prev : next;
    });
  }, []);
  const clear = useCallback(() => setKeys((prev) => (prev.size === 0 ? prev : new Set())), []);
  return useMemo(() => ({ keys, has: (key) => keys.has(key), toggle, toggleMany, retain, clear }), [keys, toggle, toggleMany, retain, clear]);
}

/** Tri-state of a set of keys: all selected, none, or "indeterminate" (some). Empty = false. */
export function checkState(selected: ReadonlySet<string>, keys: readonly string[]): boolean | "indeterminate" {
  const n = keys.filter((key) => selected.has(key)).length;
  if (n === 0) return false;
  return n === keys.length ? true : "indeterminate";
}

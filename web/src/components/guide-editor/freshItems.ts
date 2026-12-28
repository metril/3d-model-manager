/** The draft's bought items with their catalogue entry as it is now: the draft
 * holds a copy from when it was opened or the item was added, and a file may
 * have been converted since. */
import { useMemo } from "react";
import { useQueries } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { GuideOutline, HardwareOut } from "@/api/types";
import type { DraftItem } from "./draft";

export function useFreshItems(items: DraftItem[], outline: GuideOutline | null): DraftItem[] {
  const saved = useMemo(
    () => new Map(outline?.items.flatMap((i) => (i.hardware ? [[i.hardware.id, i.hardware] as const] : []))),
    [outline],
  );
  // Those the saved guide doesn't have yet are asked for one by one.
  const added = items.flatMap((i) => (i.hardware_id != null && !saved.has(i.hardware_id) ? i.hardware_id : []));
  const read = useQueries({
    queries: added.map((id) => ({
      queryKey: ["hardware", "entry", id],
      queryFn: ({ signal }: { signal: AbortSignal }) => api.get<HardwareOut>(`/hardware/${id}`, { signal }),
    })),
    combine: (results) => results.map((r) => r.data),
  });
  return useMemo(() => {
    const now = new Map(saved);
    for (const entry of read) if (entry) now.set(entry.id, entry);
    let changed = false;
    const out = items.map((item) => {
      const hardware = item.hardware_id != null ? now.get(item.hardware_id) : undefined;
      if (!hardware || hardware === item.hardware) return item;
      changed = true;
      return { ...item, hardware };
    });
    return changed ? out : items;
  }, [items, saved, read]);
}

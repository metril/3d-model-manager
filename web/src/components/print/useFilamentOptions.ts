/** Filament profiles a filament-slot override can pick: the target printer's
 * loaded AMS spools first (their colour), then its other filament profiles. */
import { useMemo } from "react";

import { usePrinterStatus } from "@/api/printers";
import { useProfiles } from "@/api/slicing";
import { amsSlotLabel } from "@/lib/amsSlot";
import { isLoadedTray } from "@/lib/presetList";
import { safeColour } from "@/components/viewer/plates";

export interface FilamentOption {
  profileId: number;
  label: string;
  colour: string | null;
  /** "AMS 1-2" for a loaded spool. */
  note?: string;
}

export function useFilamentOptions(printerId: number | null): FilamentOption[] {
  const status = usePrinterStatus(printerId ?? -1, { enabled: printerId != null });
  const profiles = useProfiles("filament", printerId != null ? { printerId } : undefined);
  const trays = status.data?.trays;
  const items = profiles.data;
  return useMemo(() => {
    const list = items ?? [];
    const used = new Set<number>();
    const out: FilamentOption[] = [];
    for (const tr of trays ?? []) {
      if (!isLoadedTray(tr)) continue;
      const brand = (tr.spool?.brand ?? "").toLowerCase();
      const mat = (tr.spool?.material_type ?? tr.material ?? tr.tray_type ?? "").toLowerCase();
      if (!mat) continue;
      const hit = list.find((p) => !used.has(p.id) && p.name.toLowerCase().includes(mat) && (!brand || p.name.toLowerCase().includes(brand)));
      if (!hit) continue;
      used.add(hit.id);
      out.push({
        profileId: hit.id,
        label: hit.name,
        colour: safeColour(tr.color) ?? safeColour(tr.spool?.color_hex) ?? null,
        note: amsSlotLabel(tr.ams_unit, tr.tray ?? tr.slot),
      });
    }
    for (const p of list) if (!used.has(p.id)) out.push({ profileId: p.id, label: p.name, colour: null });
    return out;
  }, [trays, items]);
}

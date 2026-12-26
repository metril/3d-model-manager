/**
 * Assign (or clear) the spool an AMS tray points at, from the dashboard/
 * detail chip itself (P5 Task 10). Only rendered around a chip when the
 * viewer holds `printers:control` for this printer -- the caller decides
 * that gate (`PrinterCard`/`PrinterStatusPanel`), not this component.
 *
 * `unit`/`tray` sent to `useAssignSlot` are the printer's own per-unit AMS
 * coordinates (`AmsTray.ams_unit`/`.tray`), NOT the global `.slot` id --
 * the external-spool sentinel is `ams_unit: 255, tray: 254`
 * (`app.services.spool_inventory`).
 */
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { useAssignSlot, useSpools } from "@/api/spools";
import type { AmsTray, SpoolOut } from "@/api/types";
import { SpoolForm, type SpoolFormPrefill } from "@/components/inventory/SpoolForm";
import { CheckIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { normalizeHex } from "@/components/ui/filament-chip";
import {
  Popover,
  PopoverContent,
  PopoverDescription,
  PopoverHeader,
  PopoverTitle,
  PopoverTrigger,
} from "@/components/ui/popover";
import { HT_BASE } from "@/lib/amsSlot";
import { cn } from "@/lib/utils";
import { deltaE } from "@/lib/color";

const EXTERNAL_UNIT = 255;
const EXTERNAL_TRAY = 254;

/** The printer's per-unit slot identity. Falls back to the global `slot` id
 * (unit*4+tray, the unit id itself for AMS HT, 254 = external) when the per-unit fields are absent -- never
 * silently to the external sentinel for a real AMS tray. */
function trayCoords(tray: AmsTray): { unit: number; slot: number } {
  if (tray.ams_unit != null && tray.tray != null) return { unit: tray.ams_unit, slot: tray.tray };
  if (tray.slot === EXTERNAL_TRAY) return { unit: EXTERNAL_UNIT, slot: EXTERNAL_TRAY };
  if (tray.slot >= HT_BASE) return { unit: tray.slot, slot: 0 };
  return { unit: Math.floor(tray.slot / 4), slot: tray.slot % 4 };
}

function sortedCandidates(spools: SpoolOut[], tray: AmsTray): SpoolOut[] {
  const trayType = tray.tray_type ?? tray.material ?? undefined;
  const trayColor = normalizeHex(tray.color);
  return [...spools].sort((a, b) => {
    const aSame = trayType && a.material_type === trayType ? 0 : 1;
    const bSame = trayType && b.material_type === trayType ? 0 : 1;
    if (aSame !== bSame) return aSame - bSame;
    const aDist = trayColor && a.color_hex ? deltaE(trayColor, a.color_hex) : Infinity;
    const bDist = trayColor && b.color_hex ? deltaE(trayColor, b.color_hex) : Infinity;
    return aDist - bDist;
  });
}

export function SlotAssignPopover({
  printerId,
  tray,
  children,
}: {
  printerId: number;
  tray: AmsTray;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [newSpoolOpen, setNewSpoolOpen] = useState(false);
  const spoolsQuery = useSpools({ archived: false });
  const assignSlot = useAssignSlot(printerId);

  const { unit, slot: trayIdx } = trayCoords(tray);

  const candidates = useMemo(
    () => sortedCandidates(spoolsQuery.data ?? [], tray),
    [spoolsQuery.data, tray],
  );

  function assign(spoolId: number | null) {
    assignSlot.mutate({ unit, slot: trayIdx, payload: { spool_id: spoolId } }, { onSuccess: () => setOpen(false) });
  }

  const prefill: SpoolFormPrefill = {
    material_type: tray.tray_type ?? tray.material ?? undefined,
    color_hex: normalizeHex(tray.color),
    tray_uuid: tray.tray_uuid,
  };

  return (
    <>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>{children}</PopoverTrigger>
        <PopoverContent>
          <PopoverHeader>
            <PopoverTitle>
              {tray.tray_type ?? tray.material ?? t("slotAssign.empty")}
              {tray.color ? ` · ${tray.color}` : ""}
            </PopoverTitle>
            <PopoverDescription>
              {tray.remain_pct != null ? t("slotAssign.remaining", { pct: tray.remain_pct }) : t("slotAssign.noEstimate")}
              {tray.tray_uuid ? ` · ${t("slotAssign.rfid", { uuid: tray.tray_uuid })}` : ""}
            </PopoverDescription>
          </PopoverHeader>

          <Command className="rounded-md border" aria-label={t("slotAssign.assign")}>
            <CommandInput placeholder={t("slotAssign.search")} />
            <CommandList className="max-h-56">
              {spoolsQuery.isPending ? (
                <div className="p-3 text-center text-xs text-muted-foreground">{t("slotAssign.loading")}</div>
              ) : spoolsQuery.isError ? (
                <div className="flex flex-col items-center gap-1.5 p-3 text-xs text-destructive">
                  {t("slotAssign.loadError")}
                  <Button type="button" size="sm" variant="outline" onClick={() => void spoolsQuery.refetch()}>
                    {t("slotAssign.retry")}
                  </Button>
                </div>
              ) : (
                <>
                  <CommandEmpty>{t("slotAssign.none")}</CommandEmpty>
                  <CommandGroup>
                    <CommandItem value="unassigned" disabled={assignSlot.isPending} onSelect={() => assign(null)}>
                      <CheckIcon className={cn("size-4", tray.spool ? "opacity-0" : "opacity-100")} />
                      {t("slotAssign.unassigned")}
                    </CommandItem>
                    {candidates.map((spool) => (
                      <CommandItem
                        key={spool.id}
                        value={`${spool.id} ${spool.material_type} ${spool.color_name ?? ""} ${spool.brand ?? ""}`}
                        disabled={assignSlot.isPending}
                        onSelect={() => assign(spool.id)}
                      >
                        <CheckIcon className={cn("size-4 shrink-0", tray.spool?.id === spool.id ? "opacity-100" : "opacity-0")} />
                        <span
                          aria-hidden
                          className="size-3.5 shrink-0 rounded-full ring-1 ring-foreground/20"
                          style={{ backgroundColor: spool.color_hex ?? "transparent" }}
                        />
                        <span className="min-w-0 flex-1 truncate">
                          {spool.material_type}
                          {spool.color_name ? ` · ${spool.color_name}` : ""}
                          {spool.brand ? ` (${spool.brand})` : ""}
                        </span>
                        <span className="shrink-0 text-xs text-muted-foreground">
                          {t("slotAssign.remainingG", { g: Math.round(spool.remaining_g) })}
                        </span>
                      </CommandItem>
                    ))}
                  </CommandGroup>
                </>
              )}
            </CommandList>
          </Command>

          <div className="flex items-center gap-2">
            <Button type="button" size="sm" variant="ghost" onClick={() => setNewSpoolOpen(true)}>
              {t("slotAssign.newFromTray")}
            </Button>
          </div>
        </PopoverContent>
      </Popover>
      <SpoolForm
        open={newSpoolOpen}
        onOpenChange={setNewSpoolOpen}
        prefill={prefill}
        onSaved={(spool) => {
          setNewSpoolOpen(false);
          assign(spool.id);
        }}
      />
    </>
  );
}

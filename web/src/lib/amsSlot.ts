import i18n from "@/i18n";

/** Unit id the backend gives the external spool. */
export const EXTERNAL_UNIT = 255;
/** AMS HT units are numbered from 128 and hold a single tray. */
export const HT_BASE = 128;

/** The one label for a tray position, numbered from 1: "AMS 1-2", "AMS HT 1", "External". */
export function amsSlotLabel(unit: number | null | undefined, tray: number): string {
  if (unit === EXTERNAL_UNIT) return i18n.t("amsSlot.external");
  const u = unit ?? 0;
  if (u >= HT_BASE) return i18n.t("amsSlot.ht", { n: u - HT_BASE + 1 });
  return i18n.t("amsSlot.tray", { unit: u + 1, slot: tray + 1 });
}

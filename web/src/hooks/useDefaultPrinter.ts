import { useEffect } from "react";

import { usePrinters } from "@/api/printers";
import type { ProfilesSearch } from "@/pages/profilesSearch";

/** Default to the first registered printer (also replaces a stale id), written into the URL.
 * On the page, not in the panel: on a phone the panel is not there until opened. */
export function useDefaultPrinter(printer: number | undefined, onPatch: (patch: Partial<ProfilesSearch>) => void) {
  const printers = usePrinters();
  const firstPrinterId = printers.data?.[0]?.id;
  useEffect(() => {
    const known = printers.data?.some((p) => p.id === printer) ?? false;
    if (firstPrinterId != null && (printer == null || !known)) onPatch({ printer: firstPrinterId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [printer, firstPrinterId, printers.data]);
}

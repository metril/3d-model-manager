import { useSyncExternalStore } from "react";

import { useOrcaSlicerPrinters, type OrcaSlicerPrinter } from "@/api/orcaslicer";
import { readOrcaSlicerPrinter, subscribeOrcaSlicerPrinter, writeOrcaSlicerPrinter } from "@/components/orcaslicer/orcaslicerNav";

export interface PrinterChoice {
  /** Enabled printers the user can see; the choice is only offered when there are several. */
  printers: OrcaSlicerPrinter[];
  /** The printer OrcaSlicer opens with: the remembered one if it still exists, else the first.
   * Null when there is nothing to choose (zero or one printer; the server picks the only one). */
  selectedId: number | null;
  select: (id: number) => void;
  /** Re-reads the loaded colours (call when a menu opens). */
  refresh: () => void;
}

export function usePrinterChoice(enabled: boolean): PrinterChoice {
  const query = useOrcaSlicerPrinters({ enabled });
  const remembered = useSyncExternalStore(subscribeOrcaSlicerPrinter, readOrcaSlicerPrinter, () => null);
  const printers = query.data ?? [];
  const many = printers.length > 1;
  const selectedId = many ? (printers.find((p) => p.id === remembered) ?? printers[0]).id : null;
  return { printers: many ? printers : [], selectedId, select: writeOrcaSlicerPrinter, refresh: () => void query.refetch() };
}

/** What is chosen about one import while its dialog's owner lives, and its name. */
import type { HardwareImport, HardwareImportRowStatus } from "@/api/types";
import { initialSelection, type Selection } from "./selection";

export interface Review {
  selection: Selection;
  status?: HardwareImportRowStatus;
  stock: boolean;
  /** The list again after an end. */
  open: boolean;
}

export const newReview = (): Review => ({ selection: initialSelection(), stock: false, open: false });

export const packTitle = (row: HardwareImport) => {
  const name = row.pack?.title || row.pack?.name;
  return !name || name.startsWith("file:") ? row.filename : name;
};

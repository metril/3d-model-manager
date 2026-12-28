/** What is chosen about one import while its dialog's owner lives, and its name. */
import type { HardwareImport, HardwareImportRowStatus } from "@/api/types";
import { initialSelection, type Selection } from "./selection";

export interface Review {
  selection: Selection;
  status?: HardwareImportRowStatus;
  /** The list again after an end. */
  open: boolean;
}

export const newReview = (): Review => ({ selection: initialSelection(), open: false });

export const packTitle = (row: HardwareImport) => {
  const name = row.pack?.title || row.pack?.name;
  return !name || name.startsWith("file:") ? row.filename : name;
};

export const keptSome = (undo: HardwareImport["undo"] | undefined) =>
  Boolean(undo && undo.kept.entries + undo.kept.makers + undo.kept.stock);

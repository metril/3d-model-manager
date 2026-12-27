import { isPreviewable } from "@/components/model-detail/explorer/fileMeta";
import { isSliceable } from "@/components/slice/sliceable";
import type { FileOut } from "@/api/types";

/** The single primary action a row offers at rest. */
export type PrimaryActionKind = "print" | "slice" | "preview";

export interface PrimaryGates {
  /** Printer feature on and the viewer may print to at least one printer. */
  canPrint: boolean;
  /** Slicer sidecar configured and the viewer may slice this model's files. */
  canSlice: boolean;
  /** Slicer sidecar configured and the viewer may print: a source can be sliced on the way. */
  canPrintSource: boolean;
}

/**
 * Which one action a file row leads with, by file kind: a sliced `.gcode.3mf` -> Print
 * (send to printer); a mesh/3MF/CAD source -> Slice (or Print for those who
 * can't slice this model); a previewable doc -> Preview. Anything
 * the viewer can't do (or that has no useful lead action) returns null and the row shows only
 * its menu.
 */
export function primaryActionKind(file: FileOut, gates: PrimaryGates): PrimaryActionKind | null {
  if (file.format === "gcode_3mf") return gates.canPrint && !!file.verified_at ? "print" : null;
  if (isSliceable(file)) return gates.canSlice ? "slice" : gates.canPrintSource ? "print" : null;
  if (isPreviewable(file)) return "preview";
  return null;
}

import { useAuth } from "@/api/auth";
import { useFeatures } from "@/api/features";
import { isOrcaSlicerOpenable, useOrcaSlicerEnabled } from "@/api/orcaslicer";
import type { FileOut } from "@/api/types";

/** Which slicer button a surface shows: the built-in OrcaSlicer one, the desktop deep-link one,
 * or neither yet ("pending", so the desktop button never flashes and then swaps). */
export type SlicerButtonMode = "pending" | "builtin" | "desktop";

export function useBuiltinSlicer(file: FileOut | undefined, filesPending = false): SlicerButtonMode {
  const enabled = useOrcaSlicerEnabled();
  const featuresPending = useFeatures().isPending;
  const authPending = useAuth().isPending;
  if (featuresPending || authPending || (enabled && filesPending)) return "pending";
  return enabled && file?.verified_at && isOrcaSlicerOpenable(file) ? "builtin" : "desktop";
}

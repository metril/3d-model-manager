/** The viewer state the model page shares with its dock panels. */
import { createContext, useContext } from "react";

import type { AssemblyViewState } from "@/components/viewer/assembly/useAssemblyView";
import type { FlatAction } from "@/components/viewer/guide/guideMath";
import type { GuidePlayback } from "@/components/viewer/guide/playback";

export interface ViewerStateValue {
  /** `null` while the version has no assembly. */
  assembly: AssemblyViewState | null;
  assemblyLoading: boolean;
  playback: GuidePlayback;
  /** The guide being played, flattened (empty until playback starts). */
  actions: FlatAction[];
}

export const ViewerStateContext = createContext<ViewerStateValue | null>(null);

export function useViewerState(): ViewerStateValue {
  const value = useContext(ViewerStateContext);
  if (!value) throw new Error("useViewerState must be used inside <ViewerStateProvider>");
  return value;
}

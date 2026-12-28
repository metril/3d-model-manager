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

/** The part of it that stays the same while the view is worked (explode, step):
 * the guide panels read only this, so they don't re-render with it. */
export interface GuideStateValue {
  playback: GuidePlayback;
  hasAssembly: boolean;
  assemblyLoading: boolean;
  /** Of the saved assembly; empty without one. */
  components: AssemblyViewState["doc"]["components"];
}

export const GuideStateContext = createContext<GuideStateValue | null>(null);

export function useGuideState(): GuideStateValue {
  const value = useContext(GuideStateContext);
  if (!value) throw new Error("useGuideState must be used inside <ViewerStateProvider>");
  return value;
}

export function useViewerState(): ViewerStateValue {
  const value = useContext(ViewerStateContext);
  if (!value) throw new Error("useViewerState must be used inside <ViewerStateProvider>");
  return value;
}

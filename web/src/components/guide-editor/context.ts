import { createContext, useContext } from "react";

import type { AssemblyComponent } from "@/api/assemblies";
import type { AssemblyHole, FileOut, GuideStep, ModelDetail } from "@/api/types";
import type { Draft, View } from "./draft";

/** Hardware being placed by clicking in the 3D view. */
export interface Placing {
  actionId: string;
  item: string;
  /** mm into the hole. */
  depth: number;
  /** The far end of a through hole. */
  other: boolean;
  /** The hole last placed in or chosen with the keyboard. */
  hole: AssemblyHole | null;
}

export interface EditorValue {
  placing: Placing | null;
  setPlacing: (placing: Placing | null) => void;
  model: ModelDetail;
  revisionId: number;
  files: FileOut[];
  /** The version's assembly; empty without one. */
  components: AssemblyComponent[];
  draft: Draft;
  /** Every step summed up, as the draft has it. */
  view: View;
  /** Edits with the same `merge` key in a row undo as one. */
  edit: (change: (draft: Draft) => Draft, merge?: string) => void;
  /** An edit of a step after a wait: `step` is its content at that moment, not
   * as it was when the wait began. Nothing when the step is gone. */
  editStep: (id: string, change: (draft: Draft, step: GuideStep) => Draft) => Promise<void>;
}

export const EditorContext = createContext<EditorValue | null>(null);

export function useEditor(): EditorValue {
  const value = useContext(EditorContext);
  if (!value) throw new Error("useEditor must be used inside the guide editor");
  return value;
}

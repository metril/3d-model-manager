import { createContext, useContext } from "react";

import type { AssemblyComponent } from "@/api/assemblies";
import type { FileOut, GuideStep, ModelDetail } from "@/api/types";
import type { Draft, View } from "./draft";

export interface EditorValue {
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

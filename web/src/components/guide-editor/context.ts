import { createContext, useContext } from "react";

import type { AssemblyComponent } from "@/api/assemblies";
import type { FileOut, ModelDetail } from "@/api/types";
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
}

export const EditorContext = createContext<EditorValue | null>(null);

export function useEditor(): EditorValue {
  const value = useContext(EditorContext);
  if (!value) throw new Error("useEditor must be used inside the guide editor");
  return value;
}

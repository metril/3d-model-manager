import { createContext, useContext } from "react";

import type { ExplorerSelection } from "@/components/model-detail/explorer/selection";
import type { FileOut, ModelDetail } from "@/api/types";

/** What action slots (PR 4: rename, move, new folder, upload-here, bulk delete)
 * need from the explorer without prop-drilling. */
export interface ExplorerContextValue {
  model: ModelDetail;
  canUpload: boolean;
  /** Folder currently shown ("" = revision root). */
  currentFolder: string;
  setCurrentFolder: (path: string) => void;
  selection: ExplorerSelection;
  /** The current revision's files (the details drawer resolves `printed_in` ids from it). */
  files: FileOut[];
  /** Jumps to a file: opens its folder and group, scrolls to it and flashes the row. */
  revealFile: (fileId: number) => void;
}

/** The last reveal request; a fresh object per request so repeats re-trigger. Kept apart from
 * `ExplorerContext` because every row reads it and must not re-render on selection changes. */
export const RevealContext = createContext<{ id: number } | null>(null);

export const ExplorerContext = createContext<ExplorerContextValue | null>(null);

export function useExplorer(): ExplorerContextValue {
  const ctx = useContext(ExplorerContext);
  if (!ctx) throw new Error("useExplorer must be used inside <FileExplorer>");
  return ctx;
}

/** Like `useExplorer`, but null outside the explorer (details rendered standalone). */
export function useExplorerOptional(): ExplorerContextValue | null {
  return useContext(ExplorerContext);
}

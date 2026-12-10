import { checkState, useRowSelection, type RowSelection } from "@/hooks/useRowSelection";

/** Selection keys are prefixed so folders and files share one state container. */
export const fileKey = (id: number) => `file:${id}`;
export const folderKey = (path: string) => `folder:${path}`;

export type ExplorerSelection = RowSelection;
export const useSelection = useRowSelection;
export { checkState };

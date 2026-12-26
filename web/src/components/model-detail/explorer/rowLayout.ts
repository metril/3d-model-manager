import type { ReactNode } from "react";

import { TRAILING_SLOT_FLEX, type DenseColumn } from "@/components/ui/dense-row";

/** Slot widths and columns shared by file, folder, group and upload rows so they line up. */
export const EXPLORER_SLOTS = { hoverWidth: "w-16", hoverFrom: "2xl", trailingWidth: TRAILING_SLOT_FLEX, stack: true } as const;

/** The size (or count) and date cells; every row passes both, `EMPTY_VALUE` when it has none. */
export function explorerColumns(size: ReactNode, date: ReactNode): DenseColumn[] {
  return [
    { key: "size", node: size, from: "md", className: "w-16" },
    { key: "date", node: date, from: "2xl", className: "w-24" },
  ];
}

/** Header labels for the same two columns. */
export function explorerHeaderColumns(sizeLabel: string, dateLabel: string): DenseColumn[] {
  return explorerColumns(null, null).map((c, i) => ({ ...c, label: i === 0 ? sizeLabel : dateLabel }));
}

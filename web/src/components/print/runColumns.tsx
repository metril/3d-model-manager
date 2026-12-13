/** Shared run-list column definitions (print history, dashboard recent runs): one set of widths and
 * alignments so both lists, and their headers, line up the same way. */
import type { TFunction } from "i18next";

import type { ArchiveOut } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import type { ColumnFrom, DenseColumn } from "@/components/ui/dense-row";
import { EMPTY_VALUE } from "@/lib/format";
import { archiveRating } from "@/lib/rating";

type Layout = Pick<DenseColumn, "className" | "align"> & { from: ColumnFrom };

/** Widths hold the longest realistic value ("Completed", "$1,234.56", "Dec 30, 2026, 12:45 PM"). */
export const RUN_COL = {
  result: { className: "w-22", align: "start", from: "always" },
  printer: { className: "w-24", align: "start", from: "3xl" },
  runs: { className: "w-16", align: "end", from: "5xl" },
  rating: { className: "w-14", align: "start", from: "3xl" },
  filament: { className: "w-16", align: "end", from: "4xl" },
  cost: { className: "w-16", align: "end", from: "4xl" },
  duration: { className: "w-16", align: "end", from: "xl" },
  finished: { className: "w-34", align: "end", from: "lg" },
} as const satisfies Record<string, Layout>;

export type RunColKey = keyof typeof RUN_COL;

/** One column from the shared layout; `from` can be overridden per list. */
export function runCol(key: RunColKey, label: string, node: DenseColumn["node"], opts: { from?: ColumnFrom; title?: string } = {}): DenseColumn {
  const l: Layout = RUN_COL[key];
  return { key, label, node: node ?? EMPTY_VALUE, from: opts.from ?? l.from, className: l.className, align: l.align, title: opts.title };
}

/** Good / Bad / dash for an archive's rating. */
export function ratingLabel(t: TFunction, a: Pick<ArchiveOut, "user_verdict" | "run">): string {
  const r = archiveRating(a);
  return r ? t(r === "good" ? "archiveX.verdict.goodBtn" : "archiveX.verdict.badBtn") : EMPTY_VALUE;
}

export function resultBadge(result: string, label: string) {
  const variant = result === "completed" ? "default" : result === "failed" ? "destructive" : "secondary";
  return (
    <Badge variant={variant} className="max-w-full truncate">
      {label}
    </Badge>
  );
}

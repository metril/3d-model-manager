import type { HTMLAttributes, ReactNode } from "react";

import { cn } from "@/lib/utils";
import { MiddleTruncate } from "@/components/ui/middle-truncate";

/** One file/doc row. Width-agnostic: every layout switch is a container
 * query on the enclosing `@container/files` list, never a viewport query,
 * so it stays correct when the hosting column is resized. */
export function FileRow({
  thumb,
  path,
  pathTitle,
  meta,
  facts,
  actions,
  below,
  leading,
  selected,
  nested,
  liProps,
}: {
  thumb: ReactNode;
  /** Optional control (e.g. a select checkbox), placed in its own 44px leading column. */
  leading?: ReactNode;
  /** Tints the row as selected. */
  selected?: boolean;
  /** A child of an expanded group: indented with an accent bar. */
  nested?: boolean;
  path: string;
  pathTitle?: string;
  /** Optional secondary line directly under the path (mesh/sliced stats). */
  meta?: string | null;
  /** Wrapping facts line: size, date, status, hash. */
  facts: ReactNode;
  actions: ReactNode;
  /** Full-width slot under the row (e.g. a doc preview). */
  below?: ReactNode;
  /** Extra attributes for the row (drag-and-drop handlers, state data-attributes). */
  liProps?: HTMLAttributes<HTMLLIElement>;
}) {
  const hasLead = leading != null;
  return (
    <li
      {...liProps}
      className={cn(
        "grid gap-x-3 gap-y-1 py-3 data-[drop-over=true]:bg-primary/10 data-[drop-over=true]:ring-1 data-[drop-over=true]:ring-primary/50",
        hasLead ? "grid-cols-[44px_2.5rem_minmax(0,1fr)_auto]" : "grid-cols-[2.5rem_minmax(0,1fr)_auto]",
        selected && "bg-primary/5",
        nested && "bg-muted/30 shadow-[inset_3px_0_0_0_color-mix(in_oklab,var(--color-primary)_40%,transparent)]",
      )}
    >
      {hasLead ? <div className="row-span-2 flex items-center justify-center self-center">{leading}</div> : null}
      <div className={cn("row-span-2 self-center", nested && "ml-2")}>{thumb}</div>
      <div className="min-w-0">
        <MiddleTruncate text={path} title={pathTitle ?? path} className="font-mono text-xs" />
        {meta ? (
          <div className="truncate text-[11px] text-muted-foreground" title={meta}>
            {meta}
          </div>
        ) : null}
      </div>
      <div className={cn("row-span-2 row-start-1 flex items-center gap-1 self-center", hasLead ? "col-start-4" : "col-start-3")}>{actions}</div>
      <div className={cn("flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground", hasLead ? "col-start-3" : "col-start-2")}>
        {facts}
      </div>
      {below ? <div className="col-span-full min-w-0 pt-2 [overflow-wrap:anywhere]">{below}</div> : null}
    </li>
  );
}

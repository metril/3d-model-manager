import type { HTMLAttributes, ReactNode, Ref } from "react";

import { cn } from "@/lib/utils";

/** Container-query breakpoint at which a right-hand column appears. */
export type ColumnFrom = "sm" | "md" | "lg" | "xl" | "2xl";

const FROM: Record<ColumnFrom, string> = {
  sm: "@sm/files:block",
  md: "@md/files:block",
  lg: "@lg/files:block",
  xl: "@xl/files:block",
  "2xl": "@2xl/files:block",
};

export interface DenseColumn {
  key: string;
  node: ReactNode;
  /** Narrowest enclosing `@container/files` width that still shows this column. */
  from?: ColumnFrom;
  /** Tailwind width class, e.g. `w-16`. */
  className?: string;
}

/**
 * One-line (~44px) list row: checkbox slot (revealed on hover/selection), thumb, name with muted
 * inline meta, right-aligned columns that drop out via container queries, hover-only actions,
 * a trailing slot (split button) and a kebab. Width-agnostic: hosts must sit inside an
 * `@container/files` ancestor (any list element with that class).
 */
export function DenseRow({
  expander,
  leading,
  thumb,
  name,
  nameTitle,
  meta,
  columns = [],
  hoverActions,
  trailing,
  kebab,
  selected,
  nested,
  below,
  liProps,
  liRef,
  className,
}: {
  /** Always-visible chevron slot (details drawer / group expander), before the checkbox. Pass
   * `null` to keep the column aligned on rows that have nothing to expand. */
  expander?: ReactNode;
  /** Checkbox (or any control) in the leading slot; hidden until hover/selected/focus. */
  leading?: ReactNode;
  thumb?: ReactNode;
  name: ReactNode;
  nameTitle?: string;
  /** Muted inline text after the name (chips, key stats). */
  meta?: ReactNode;
  columns?: DenseColumn[];
  /** Icon buttons shown on hover/focus (always on touch). */
  hoverActions?: ReactNode;
  trailing?: ReactNode;
  kebab?: ReactNode;
  selected?: boolean;
  /** Child of an expanded group: indented with an accent bar. */
  nested?: boolean;
  /** Full-width drawer under the row (details, upload errors). */
  below?: ReactNode;
  liProps?: HTMLAttributes<HTMLLIElement>;
  liRef?: Ref<HTMLLIElement>;
  className?: string;
}) {
  return (
    <li
      {...liProps}
      ref={liRef}
      data-selected={selected ? "true" : undefined}
      className={cn(
        "group/row relative border-b border-border/50 last:border-b-0 data-[drop-over=true]:bg-primary/10 data-[drop-over=true]:ring-1 data-[drop-over=true]:ring-primary/50",
        selected ? "bg-primary/10" : "hover:bg-muted/60",
        nested && "bg-muted/30 shadow-[inset_3px_0_0_0_color-mix(in_oklab,var(--color-primary)_40%,transparent)]",
        liProps?.className,
        className,
      )}
    >
      <div className={cn("flex h-11 min-w-0 items-center gap-2 px-2", nested && "pl-5")}>
        {expander !== undefined ? <div className="flex size-6 shrink-0 items-center justify-center">{expander}</div> : null}
        <div
          className={cn(
            "flex w-5 shrink-0 items-center justify-center transition-opacity",
            !selected && "opacity-0 group-hover/row:opacity-100 group-focus-within/row:opacity-100 pointer-coarse:opacity-100",
          )}
        >
          {leading}
        </div>
        {thumb ? <div className="flex size-8 shrink-0 items-center justify-center overflow-hidden rounded">{thumb}</div> : null}
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <span className="min-w-10 shrink truncate font-mono text-[13px]" title={nameTitle}>
            {name}
          </span>
          {meta ? <span className="flex min-w-0 shrink-[3] items-center gap-1.5 truncate text-xs text-muted-foreground">{meta}</span> : null}
        </div>
        {columns.map((col) => (
          <span key={col.key} className={cn("hidden shrink-0 text-right text-xs whitespace-nowrap text-muted-foreground tabular-nums", FROM[col.from ?? "md"], col.className ?? "w-20")}>
            {col.node}
          </span>
        ))}
        {hoverActions ? (
          <div className="flex shrink-0 items-center opacity-0 transition-opacity group-hover/row:opacity-100 group-focus-within/row:opacity-100 pointer-coarse:opacity-100">
            {hoverActions}
          </div>
        ) : null}
        {trailing ? <div className="flex min-w-[6.5rem] shrink-0 items-center justify-end">{trailing}</div> : null}
        {kebab ? <div className="flex shrink-0 items-center">{kebab}</div> : null}
      </div>
      {below}
    </li>
  );
}

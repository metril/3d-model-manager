import { ROW_LINE } from "@/components/ui/row-line";
import type { HTMLAttributes, ReactNode, Ref } from "react";

import { cn } from "@/lib/utils";

/** Container-query breakpoint at which a right-hand column appears; `always` never hides. */
export type ColumnFrom = "always" | "xs" | "sm" | "md" | "lg" | "xl" | "2xl" | "3xl" | "4xl" | "5xl" | "6xl" | "7xl";

const FROM: Record<ColumnFrom, string> = {
  always: "block",
  xs: "hidden @xs/files:block",
  sm: "hidden @sm/files:block",
  md: "hidden @md/files:block",
  lg: "hidden @lg/files:block",
  xl: "hidden @xl/files:block",
  "2xl": "hidden @2xl/files:block",
  "3xl": "hidden @3xl/files:block",
  "4xl": "hidden @4xl/files:block",
  "5xl": "hidden @5xl/files:block",
  "6xl": "hidden @6xl/files:block",
  "7xl": "hidden @7xl/files:block",
};

export interface DenseColumn {
  key: string;
  node: ReactNode;
  /** Narrowest enclosing `@container/files` width that still shows this column (default `md`). */
  from?: ColumnFrom;
  /** Tailwind width class, e.g. `w-16`. Size it for the longest realistic value. */
  className?: string;
  /** Cell and header-label alignment: numbers end, text starts (default `end`). */
  align?: "start" | "end";
  /** Header label (only read by `DenseHeader`). */
  label?: ReactNode;
  /** Native tooltip for a truncated cell. */
  title?: string;
}

/** `after` = an end-aligned column comes earlier in the definitions (shown or not): a start-aligned
 * cell then gets extra space, so it never reads as part of the number before it. */
const cellClass = (col: DenseColumn, after = false) =>
  cn(
    after && col.align === "start" && "ml-2",
    "shrink-0 truncate text-xs whitespace-nowrap",
    FROM[col.from ?? "md"],
    col.align === "start" ? "text-left" : "text-right",
    col.className ?? "w-20",
  );

/** Display classes for the hover-actions slot (flex in rows; the header copy only needs the same visibility). */
const HOVER_FROM: Record<"always" | "sm" | "md" | "lg" | "2xl", string> = {
  always: "flex",
  sm: "hidden @sm/files:flex",
  md: "hidden @md/files:flex",
  lg: "hidden @lg/files:flex",
  "2xl": "hidden @2xl/files:flex",
};

/** Width of the fixed trailing (split button) slot. */
export const TRAILING_SLOT = "w-[6.5rem]";
/** Trailing slot that narrows in a small list (split button primary truncates; pair with `SplitButton fill`). */
export const TRAILING_SLOT_FLEX = "w-[5.5rem] @md/files:w-[6.5rem]";
/** Width of the kebab slot. */
export const KEBAB_SLOT = "w-7";

/** Slot widths shared by `DenseRow` and `DenseHeader`; a slot is only rendered when its width is given. */
export interface DenseSlots {
  /** Expander chevron slot. */
  expander?: boolean;
  /** Checkbox slot. */
  leading?: boolean;
  /** Thumbnail slot. */
  thumb?: boolean;
  /** Width class of the hover-actions slot; reserved even on rows with none. */
  hoverWidth?: string;
  /** Narrowest container that still shows the hover slot (default `always`); use `md` when the kebab repeats its actions. */
  hoverFrom?: "always" | "sm" | "md" | "lg" | "2xl";
  /** Width class of the trailing slot; reserved even on rows with none. */
  trailingWidth?: string;
  /** Reserve the kebab slot. */
  kebab?: boolean;
  /** In a list narrower than `@md`, give the name a line of its own, with meta and actions below. */
  stack?: boolean;
}

/**
 * Column labels built from the same `columns` and slots as the rows, so labels sit exactly over
 * cells and share their container-query visibility. Render it as a sibling before the `ul`, both
 * inside one `@container/files` element (a plain div: labels are real text, read in order).
 */
export function DenseHeader({
  columns = [],
  nameLabel,
  className,
  expander,
  leading,
  thumb,
  hoverWidth,
  hoverFrom = "always",
  trailingWidth,
  kebab,
}: Omit<DenseSlots, "leading"> & {
  /** `true` reserves the checkbox slot; a node (e.g. a select-all checkbox) fills it. */
  leading?: ReactNode;
  columns?: DenseColumn[];
  nameLabel?: ReactNode;
  className?: string;
}) {
  return (
    <div
      data-testid="dense-header"
      className={cn(
        "flex h-7 min-w-0 items-center gap-2 border-b border-border px-2 text-xs font-medium text-muted-foreground",
        className,
      )}
    >
      {expander ? <div className="size-6 shrink-0" /> : null}
      {leading ? <div className="flex w-5 shrink-0 items-center justify-center">{leading === true ? null : leading}</div> : null}
      {thumb ? <div className="size-8 shrink-0" /> : null}
      <div data-col="name" className="min-w-10 flex-1 truncate">{nameLabel}</div>
      {columns.map((col, i) => (
        <span key={col.key} data-col={col.key} className={cellClass(col, columns.slice(0, i).some((c) => c.align !== "start"))}>
          {col.label}
        </span>
      ))}
      {hoverWidth ? <div data-col="hover" className={cn("shrink-0", HOVER_FROM[hoverFrom], hoverWidth)} /> : null}
      {trailingWidth ? <div data-col="trailing" className={cn("shrink-0", trailingWidth)} /> : null}
      {kebab ? <div data-col="kebab" className={cn("shrink-0", KEBAB_SLOT)} /> : null}
    </div>
  );
}

/**
 * One-line (~44px) list row: checkbox slot (revealed on hover/selection), thumb, name with muted
 * inline meta, fixed-width columns that drop out via container queries, hover-only actions,
 * a trailing slot (split button) and a kebab. Anything comparable between rows goes in `columns`;
 * `meta` is only for free-form chips. Slots (`hoverWidth`, `trailingWidth`, `kebab`) are reserved
 * even on rows that leave them empty, so cells line up with their neighbours and with `DenseHeader`. Width-agnostic: hosts must sit inside an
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
  hoverWidth,
  hoverFrom = "always",
  trailingWidth,
  selected,
  nested,
  below,
  liProps,
  liRef,
  className,
  stack,
}: {
  /** See `DenseSlots.stack`. */
  stack?: boolean;
  /** Always-visible chevron slot (details drawer / group expander), before the checkbox. Pass
   * `null` to keep the column aligned on rows that have nothing to expand. */
  expander?: ReactNode;
  /** Checkbox (or any control) in the leading slot; hidden until hover/selected/focus. Omit the prop for lists with no checkboxes; `null` reserves the slot on a row without one. */
  leading?: ReactNode;
  thumb?: ReactNode;
  name: ReactNode;
  nameTitle?: string;
  /** Muted inline text after the name (chips, key stats). */
  meta?: ReactNode;
  columns?: DenseColumn[];
  /** Icon buttons shown on hover/focus (always on touch). */
  hoverActions?: ReactNode;
  /** Reserve the hover-actions slot at this width class (e.g. `w-16`), even with no actions. */
  hoverWidth?: string;
  /** Narrowest container that still shows the hover slot (default `always`). */
  hoverFrom?: "always" | "sm" | "md" | "lg" | "2xl";
  trailing?: ReactNode;
  /** Reserve the trailing slot at this width class (e.g. `TRAILING_SLOT`), even with no trailing. */
  trailingWidth?: string;
  /** Kebab menu; pass `null` to reserve the slot on rows without one. */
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
        ROW_LINE,
        "group/row relative data-[drop-over=true]:bg-primary/10 data-[drop-over=true]:ring-1 data-[drop-over=true]:ring-primary/50",
        selected ? "bg-primary/10" : "hover:bg-muted/60",
        nested && "bg-muted/30 shadow-[inset_3px_0_0_0_color-mix(in_oklab,var(--color-primary)_40%,transparent)]",
        liProps?.className,
        className,
      )}
    >
      <div
        className={cn(
          "flex h-11 min-w-0 items-center gap-2 px-2",
          stack && "@max-md/files:h-auto @max-md/files:min-h-11 @max-md/files:flex-wrap @max-md/files:gap-y-0.5 @max-md/files:py-1.5",
          nested && "pl-5",
        )}
      >
        {expander !== undefined ? <div className="flex size-6 shrink-0 items-center justify-center">{expander}</div> : null}
        {leading !== undefined ? (
          <div
            className={cn(
              "flex w-5 shrink-0 items-center justify-center transition-opacity",
              !selected && "opacity-0 group-hover/row:opacity-100 group-focus-within/row:opacity-100 pointer-coarse:opacity-100",
            )}
          >
            {leading}
          </div>
        ) : null}
        {thumb ? <div className="flex size-8 shrink-0 items-center justify-center overflow-hidden rounded">{thumb}</div> : null}
        <div data-col="name" className={cn("flex min-w-0 flex-1 items-center gap-2", stack && "@max-md/files:contents")}>
          <span className={cn("min-w-10 shrink truncate font-mono text-[13px]", stack && "@max-md/files:flex-1")} title={nameTitle}>
            {name}
          </span>
          {meta ? (
            <span
              className={cn(
                "flex min-w-0 shrink-[3] items-center gap-1.5 truncate text-xs text-muted-foreground",
                stack && "@max-md/files:order-2 @max-md/files:flex-1",
              )}
            >
              {meta}
            </span>
          ) : null}
        </div>
        {stack ? <div aria-hidden="true" className="order-1 hidden h-0 basis-full @max-md/files:block" /> : null}
        {columns.map((col, i) => (
          <span key={col.key} data-col={col.key} className={cn(cellClass(col, columns.slice(0, i).some((c) => c.align !== "start")), "text-muted-foreground tabular-nums")} title={col.title}>
            {col.node}
          </span>
        ))}
        {hoverWidth || hoverActions ? (
          <div
            data-col="hover"
            className={cn(
              "shrink-0 items-center justify-end opacity-0 transition-opacity group-hover/row:opacity-100 group-focus-within/row:opacity-100 pointer-coarse:opacity-100",
              HOVER_FROM[hoverFrom],
              hoverWidth,
            )}
          >
            {hoverActions}
          </div>
        ) : null}
        {trailingWidth || trailing ? (
          <div
            data-col="trailing"
            className={cn("flex shrink-0 items-center justify-end", trailingWidth ?? TRAILING_SLOT, stack && "@max-md/files:order-3 @max-md/files:ml-auto @max-md/files:w-[6.5rem]")}
          >
            {trailing}
          </div>
        ) : null}
        {kebab !== undefined ? (
          <div data-col="kebab" className={cn("flex shrink-0 items-center justify-end", KEBAB_SLOT, stack && "@max-md/files:order-3")}>
            {kebab}
          </div>
        ) : null}
      </div>
      {below}
    </li>
  );
}

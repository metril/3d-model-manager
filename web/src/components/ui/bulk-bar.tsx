import type { ReactNode } from "react";
import { XIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** A selection bar's buttons: one size, and opaque enough to read on its tint. */
export const BAR_SIZE = "h-8 w-20 px-1 sm:w-26";
export const BAR = `${BAR_SIZE} border-foreground/55 bg-card text-foreground dark:border-foreground/45 dark:bg-card dark:hover:bg-muted dark:aria-expanded:bg-muted`;
/** The outline buttons' hover and open-menu fill, which the bar's own fill would otherwise win over. */
const HOVERED =
  "[&_[data-variant=outline]:hover]:bg-muted [&_[data-variant=outline][aria-expanded=true]]:bg-muted dark:[&_[data-variant=outline]:hover]:bg-muted dark:[&_[data-variant=outline][aria-expanded=true]]:bg-muted";

/**
 * Selection bar that takes over a sticky toolbar's slot while something is selected:
 * count, bulk actions, clear. Render it instead of the toolbar (same sticky container).
 */
export function BulkBar({
  count,
  countLabel,
  clearLabel,
  onClear,
  children,
  className,
}: {
  count: number;
  /** Already-localised "N selected". */
  countLabel: string;
  clearLabel: string;
  onClear: () => void;
  /** Action buttons (`size="sm"`). */
  children?: ReactNode;
  className?: string;
}) {
  return (
    <div
      role="toolbar"
      aria-label={countLabel}
      data-count={count}
      className={cn("flex min-h-12 flex-wrap items-center gap-2 border-b bg-primary/10 px-3 py-2 [&_[data-variant=outline]]:border-foreground/55 [&_[data-variant=outline]]:bg-card [&_[data-variant=outline]]:text-foreground dark:[&_[data-variant=outline]]:border-foreground/45 dark:[&_[data-variant=outline]]:bg-card", HOVERED, className)}
    >
      <span className="mr-1 text-sm font-semibold">{countLabel}</span>
      {children}
      <span className="flex-1" />
      <Button type="button" size="icon-sm" variant="ghost" aria-label={clearLabel} onClick={onClear}>
        <XIcon className="size-4" />
      </Button>
    </div>
  );
}

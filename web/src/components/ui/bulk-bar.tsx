import type { ReactNode } from "react";
import { XIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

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
      className={cn("flex min-h-12 flex-wrap items-center gap-2 border-b bg-primary/10 px-3 py-2", className)}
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

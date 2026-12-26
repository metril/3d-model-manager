import { TriangleRightIcon } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

/** Marks a row as a design source: teal, with words, so it is not missed. */
export function DesignSourceChip({ label, className }: { label: string; className?: string }) {
  return (
    <Badge variant="ghost" title={label} data-testid="design-source-chip" className={cn("max-w-full shrink-0 justify-start bg-primary/15 px-1.5 text-teal-800 dark:text-primary", className)}>
      <TriangleRightIcon />
      <span className="truncate">{label}</span>
    </Badge>
  );
}

/** The chip on a list row: beside the name in a wide list, on its own line under the row in a
 * narrow one, where a chip beside the name would be cut to nothing. */
export function RowSourceChip({ label, placement }: { label: string; placement: "beside" | "under" }) {
  if (placement === "beside") return <DesignSourceChip label={label} className="hidden @md/files:inline-flex" />;
  return (
    <div className="flex min-w-0 pr-2 pb-1.5 pl-16 @md/files:hidden">
      <DesignSourceChip label={label} />
    </div>
  );
}

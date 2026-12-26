import { TriangleRightIcon } from "lucide-react";

import { Badge } from "@/components/ui/badge";

/** Marks a row as a design source. In a narrow list only the icon shows (the text stays readable
 * to screen readers), so the file name keeps its room. */
export function DesignSourceChip({ label }: { label: string }) {
  return (
    <Badge variant="ghost" title={label} data-testid="design-source-chip" className="h-5 shrink-0 bg-primary/15 px-1.5 text-teal-800 dark:text-primary">
      <TriangleRightIcon />
      <span className="sr-only @md/files:not-sr-only">{label}</span>
    </Badge>
  );
}

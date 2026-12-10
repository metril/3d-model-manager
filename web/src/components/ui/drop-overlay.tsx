import { UploadCloudIcon } from "lucide-react";

import { cn } from "@/lib/utils";

/** Dashed full-container overlay shown while OS files are dragged over a drop target.
 * Place inside a `relative` container; it never intercepts pointer events. */
export function DropOverlay({
  active,
  title,
  hint,
  className,
}: {
  active: boolean;
  title: string;
  hint?: string;
  className?: string;
}) {
  if (!active) return null;
  return (
    <div
      role="status"
      data-testid="drop-overlay"
      className={cn(
        "pointer-events-none absolute inset-2 z-30 flex flex-col items-center justify-center gap-2 rounded-lg border-2 border-dashed border-primary bg-background/90",
        className,
      )}
    >
      <UploadCloudIcon className="size-9 text-primary" aria-hidden />
      <span className="text-base font-semibold">{title}</span>
      {hint ? <span className="text-sm text-muted-foreground">{hint}</span> : null}
    </div>
  );
}

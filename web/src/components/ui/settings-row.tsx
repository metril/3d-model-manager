import { useId, type ReactNode } from "react";
import { RotateCcwIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { ROW_LINE } from "@/components/ui/row-line";
import { cn } from "@/lib/utils";

/** Control widths: only two. `compact` (110px) for every number field (including its unit) and
 * short select; `full` for names, paths and long selects. */
export type SettingsControlWidth = "compact" | "full";

const WIDTH: Record<SettingsControlWidth, string> = {
  compact: "w-[110px] shrink-0",
  full: "w-full min-w-0",
};

/**
 * One setting: label, then control (switches included), as a full-width line that spans
 * both columns of the enclosing `SettingsCard` grid (subgrid) with a divider and hover.
 * A changed value shows a teal dot, a teal control, "was X" and a reset button.
 * `children` receives the generated control id via the render-prop form.
 */
export function SettingsRow({
  label,
  hint,
  width = "compact",
  changed,
  was,
  resetLabel,
  onReset,
  children,
  className,
  lead,
  testId,
  controlId,
}: {
  label: ReactNode;
  hint?: ReactNode;
  width?: SettingsControlWidth;
  changed?: boolean;
  /** Previous (saved) value, already formatted. */
  was?: ReactNode;
  resetLabel?: string;
  onReset?: () => void;
  children: ReactNode | ((controlId: string) => ReactNode);
  className?: string;
  /** Leading control before the label (e.g. an override tick box). */
  lead?: ReactNode;
  testId?: string;
  /** Overrides the generated control id (keeps stable ids for existing selectors). */
  controlId?: string;
}) {
  const generatedId = useId();
  const id = controlId ?? generatedId;
  return (
    <div
      data-slot="settings-row"
      data-changed={changed ? "true" : undefined}
      data-testid={testId}
      className={cn(
        "col-span-2 grid min-h-11 grid-cols-subgrid items-center gap-x-3 py-1.5 hover:bg-muted/40",
        ROW_LINE,
        className,
      )}
    >
      <div className="flex min-w-0 items-center gap-2">
      {lead}
      <label htmlFor={id} className="flex min-w-0 items-center gap-1.5 text-[13px]">
        <span
          aria-hidden
          className={cn("size-1.5 shrink-0 rounded-full", changed ? "bg-primary" : "bg-transparent")}
          data-testid={changed ? "changed-dot" : undefined}
        />
        <span className="min-w-0 truncate" title={typeof label === "string" ? label : undefined}>
          {label}
        </span>
      </label>
      </div>
      <div className="flex min-w-0 items-center gap-2">
        <div
          className={cn(
            WIDTH[width],
            "data-[changed=true]:[&_button[role=combobox]]:border-primary data-[changed=true]:[&_input]:border-primary data-[changed=true]:[&_input]:text-primary",
          )}
          data-changed={changed ? "true" : undefined}
        >
          {typeof children === "function" ? children(id) : children}
        </div>
        {changed && was !== undefined ? <span className="min-w-0 truncate text-xs text-muted-foreground">{was}</span> : null}
        {changed && onReset ? (
          <Button type="button" size="icon-xs" variant="ghost" aria-label={resetLabel} title={resetLabel} onClick={onReset}>
            <RotateCcwIcon className="size-3.5" />
          </Button>
        ) : null}
        {hint ? <span className="min-w-0 truncate text-xs text-muted-foreground">{hint}</span> : null}
      </div>
    </div>
  );
}

import type { ReactNode } from "react";
import { ChevronDownIcon, type LucideIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { OverflowGroups, type OverflowGroup } from "@/components/ui/overflow-menu";
import { visibleGroups } from "@/lib/overflowGroups";
import { cn } from "@/lib/utils";

/**
 * Primary action + dropdown of alternatives. With no `primary` (or `primaryLabel`) it
 * degrades to just the dropdown trigger; with no visible menu items to just the primary.
 */
export function SplitButton({
  primaryLabel,
  primaryIcon: Icon,
  onPrimary,
  primaryAriaLabel,
  primaryDisabled,
  disabled,
  groups,
  menuAriaLabel,
  dialogs,
  className,
  fill,
  size = "sm",
}: {
  primaryLabel?: string;
  primaryIcon?: LucideIcon;
  onPrimary?: () => void;
  primaryAriaLabel?: string;
  primaryDisabled?: boolean;
  /** Both halves: the menu too. */
  disabled?: boolean;
  groups: OverflowGroup[];
  menuAriaLabel: string;
  /** Dialogs owned by the actions (rendered beside the button so they outlive the menu). */
  dialogs?: ReactNode;
  className?: string;
  /** Stretch to the parent width (the primary takes the free space), for fixed-width slots. */
  fill?: boolean;
  size?: "sm" | "default";
}) {
  const visible = visibleGroups(groups);
  const hasPrimary = !!primaryLabel && !!onPrimary;
  if (!hasPrimary && visible.length === 0) return <>{dialogs}</>;
  return (
    <div className={cn("inline-flex", fill && "w-full justify-end", className)} data-slot="split-button">
      {hasPrimary ? (
        <Button
          type="button"
          variant="outline"
          size={size}
          className={cn("min-w-14", fill && "min-w-0 flex-1", visible.length > 0 && "rounded-r-none")}
          disabled={disabled || primaryDisabled}
          aria-label={primaryAriaLabel ?? primaryLabel}
          onClick={onPrimary}
        >
          {Icon ? <Icon className="size-3.5 shrink-0" /> : null}
          <span className="truncate">{primaryLabel}</span>
        </Button>
      ) : null}
      {visible.length > 0 ? (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              type="button"
              variant="outline"
              size={size}
              disabled={disabled}
              className={cn("px-1.5", hasPrimary && "rounded-l-none border-l-0")}
              aria-label={menuAriaLabel}
            >
              <ChevronDownIcon className="size-3.5" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="min-w-48">
            <OverflowGroups groups={visible} />
          </DropdownMenuContent>
        </DropdownMenu>
      ) : null}
      {dialogs}
    </div>
  );
}

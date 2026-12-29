/**
 * The one "more actions" menu used on every row and card: a MoreHorizontal
 * ghost-icon trigger and labeled groups of items. Hidden items and empty
 * groups are skipped; groups are separated by a rule.
 */
import { Fragment, useState, type ComponentProps, type ReactNode } from "react";
import { CheckIcon, MoreHorizontalIcon, type LucideIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { visibleGroups } from "@/lib/overflowGroups";
import { useOnRelocate } from "@/lib/windowRelocate";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export interface OverflowItem {
  id: string;
  label: string;
  icon?: LucideIcon;
  /** Receives the menu event so callers can `preventDefault()` to keep the menu open. */
  onSelect?: (event: Event) => void;
  /** Renders the item as a plain link (e.g. downloads). */
  href?: string;
  /** With `href`: hint the browser to download rather than navigate. */
  download?: boolean;
  disabled?: boolean;
  destructive?: boolean;
  hidden?: boolean;
  /** Accessible name when the visible label is ambiguous (per-row paths). */
  ariaLabel?: string;
  title?: string;
  /** Radio-style choice: shows a check on the selected item (`false` = a blank gap, so a
   * group of choices lines up). Leave undefined for a normal action. */
  checked?: boolean;
  /** Colour dots shown after the label (e.g. a printer's loaded filaments). */
  swatches?: string[];
  /** Opens these menu items beside it instead of acting. */
  submenu?: ReactNode;
}

export interface OverflowGroup {
  label?: string;
  items: OverflowItem[];
}

export function OverflowMenu({
  groups,
  align = "end",
  ariaLabel,
  triggerClassName,
  size = "icon-sm",
  variant = "ghost",
}: {
  groups: OverflowGroup[];
  align?: "start" | "center" | "end";
  ariaLabel?: string;
  triggerClassName?: string;
  size?: ComponentProps<typeof Button>["size"];
  variant?: ComponentProps<typeof Button>["variant"];
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  // The menu is anchored to the old window's document once the panel moves.
  useOnRelocate(() => setOpen(false));
  const visible = visibleGroups(groups);
  if (visible.length === 0) return null;
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant={variant} size={size} className={triggerClassName} aria-label={ariaLabel ?? t("common.moreActions")}>
          <MoreHorizontalIcon className="size-4" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align={align} className="min-w-48">
        <OverflowGroups groups={visible} />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** The labelled, separated item list shared by every dropdown built from `OverflowGroup`s
 * (the kebab menu, split-button menus, context menus). Render inside a `DropdownMenuContent`. */
export function OverflowGroups({ groups }: { groups: OverflowGroup[] }) {
  return (
    <>
      {groups.map((g, gi) => (
        <Fragment key={g.label ?? gi}>
          {gi > 0 ? <DropdownMenuSeparator /> : null}
          {g.label ? <DropdownMenuLabel className="text-xs text-muted-foreground">{g.label}</DropdownMenuLabel> : null}
          {g.items.map((item) => {
            const Icon = item.icon;
            const body = <ItemBody item={item} Icon={Icon} />;
            const common = {
              "aria-label": item.ariaLabel,
              title: item.title,
              variant: item.destructive ? ("destructive" as const) : ("default" as const),
            };
            if (item.submenu) {
              return (
                <DropdownMenuSub key={item.id}>
                  <DropdownMenuSubTrigger disabled={item.disabled}>{body}</DropdownMenuSubTrigger>
                  <DropdownMenuSubContent className="max-h-(--radix-dropdown-menu-content-available-height) overflow-y-auto">
                    {item.submenu}
                  </DropdownMenuSubContent>
                </DropdownMenuSub>
              );
            }
            return item.href && !item.disabled ? (
              <DropdownMenuItem key={item.id} asChild {...common}>
                <a href={item.href} download={item.download || undefined}>{body}</a>
              </DropdownMenuItem>
            ) : (
              <DropdownMenuItem key={item.id} disabled={item.disabled} onSelect={item.onSelect} {...common}>
                {body}
              </DropdownMenuItem>
            );
          })}
        </Fragment>
      ))}
    </>
  );
}

/** The icon/check, label and colour dots of one menu item (shared with the context menu). */
export function ItemBody({ item, Icon }: { item: OverflowItem; Icon?: LucideIcon }) {
  return (
    <>
      {item.checked !== undefined ? <CheckIcon className={item.checked ? "size-4" : "size-4 opacity-0"} aria-hidden /> : null}
      {Icon ? <Icon className="size-4" /> : null}
      {item.label}
      {item.swatches?.length ? (
        <span className="ml-auto flex gap-1 pl-3" aria-hidden>
          {item.swatches.map((c, i) => (
            <span key={i} className="size-3 rounded-full ring-1 ring-foreground/20" style={{ backgroundColor: c }} />
          ))}
        </span>
      ) : null}
    </>
  );
}

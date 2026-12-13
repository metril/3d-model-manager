import { Fragment, useState, type ReactNode } from "react";
import { ContextMenu } from "radix-ui";

import type { OverflowGroup } from "@/components/ui/overflow-menu";
import { visibleGroups } from "@/lib/overflowGroups";
import { usePortalContainer } from "@/lib/portalContainer";
import { cn } from "@/lib/utils";
import { useOnRelocate } from "@/lib/windowRelocate";

const ITEM =
  "relative flex cursor-default items-center gap-1.5 whitespace-nowrap rounded-md px-1.5 py-1 text-sm outline-hidden select-none focus:bg-accent focus:text-accent-foreground data-[variant=destructive]:text-destructive data-[variant=destructive]:focus:bg-destructive/10 data-disabled:pointer-events-none data-disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4";

/** Right-click menu over `children`, built from the same `OverflowGroup`s as the kebab menu so
 * both always offer the same actions. Renders just `children` when no item is visible. */
export function OverflowContextMenu({ groups, children }: { groups: OverflowGroup[]; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const container = usePortalContainer();
  useOnRelocate(() => setOpen(false));
  const visible = visibleGroups(groups);
  if (visible.length === 0) return <>{children}</>;
  return (
    <ContextMenu.Root open={open} onOpenChange={setOpen}>
      <ContextMenu.Trigger asChild>{children}</ContextMenu.Trigger>
      <ContextMenu.Portal container={container}>
        <ContextMenu.Content className="z-50 min-w-44 overflow-hidden rounded-lg bg-popover p-1 text-popover-foreground shadow-elevation-2 ring-1 ring-foreground/10">
          {visible.map((group, gi) => (
            <Fragment key={group.label ?? gi}>
              {gi > 0 ? <ContextMenu.Separator className="-mx-1 my-1 h-px bg-border" /> : null}
              {group.label ? <ContextMenu.Label className="px-1.5 py-1 text-xs text-muted-foreground">{group.label}</ContextMenu.Label> : null}
              {group.items.map((item) => {
                const Icon = item.icon;
                return (
                  <ContextMenu.Item
                    key={item.id}
                    disabled={item.disabled}
                    data-variant={item.destructive ? "destructive" : "default"}
                    className={cn(ITEM)}
                    onSelect={item.onSelect}
                  >
                    {Icon ? <Icon className="size-4" /> : null}
                    {item.label}
                  </ContextMenu.Item>
                );
              })}
            </Fragment>
          ))}
        </ContextMenu.Content>
      </ContextMenu.Portal>
    </ContextMenu.Root>
  );
}

import { useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { PanelLeftCloseIcon, PanelLeftOpenIcon, type LucideIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { SIDEBAR_MAX_REM, SIDEBAR_MIN_REM, type SidebarPrefs } from "@/hooks/useSidebarPrefs";
import { cn } from "@/lib/utils";

export interface SidebarItem {
  id: string;
  label: string;
  count?: number;
  /** Small leading marker (colour dot, `#`). */
  marker?: ReactNode;
  active?: boolean;
  onSelect: () => void;
}

export interface SidebarSection {
  id: string;
  label: string;
  /** Icon shown for the section on the collapsed rail. */
  icon: LucideIcon;
  items?: SidebarItem[];
  /** Custom body (e.g. a folder tree); rendered after `items`. */
  children?: ReactNode;
  /** Header action such as "+ New folder". */
  action?: { label: string; icon: LucideIcon; onClick: () => void };
  hidden?: boolean;
}

/**
 * Finder/Drive-style filter sidebar: titled sections with counted, highlightable items, an
 * optional custom body per section, collapsible to an icon rail and resizable between 11 and
 * 20rem. It never scrolls with the page: place it in a flex row whose height is bounded and
 * the sidebar scrolls on its own.
 */
export function FilterSidebar({
  sections,
  prefs,
  ariaLabel,
  collapseLabel,
  expandLabel,
  resizeLabel,
  className,
}: {
  sections: SidebarSection[];
  prefs: SidebarPrefs;
  ariaLabel: string;
  collapseLabel: string;
  expandLabel: string;
  resizeLabel: string;
  className?: string;
}) {
  const visible = sections.filter((s) => !s.hidden);
  const { collapsed, rem, setCollapsed, setRem } = prefs;
  const drag = useRef<{ startX: number; startRem: number } | null>(null);
  const [resizing, setResizing] = useState(false);

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    drag.current = { startX: event.clientX, startRem: rem };
    event.currentTarget.setPointerCapture(event.pointerId);
    setResizing(true);
  }
  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    if (!drag.current) return;
    const root = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
    setRem(drag.current.startRem + (event.clientX - drag.current.startX) / root);
  }
  function onPointerUp() {
    drag.current = null;
    setResizing(false);
  }
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "ArrowLeft") setRem(rem - 1);
    else if (event.key === "ArrowRight") setRem(rem + 1);
    else return;
    event.preventDefault();
  }

  const toggle = (
    <Button
      type="button"
      size="icon-sm"
      variant="ghost"
      aria-label={collapsed ? expandLabel : collapseLabel}
      aria-expanded={!collapsed}
      onClick={() => setCollapsed(!collapsed)}
    >
      {collapsed ? <PanelLeftOpenIcon className="size-4" /> : <PanelLeftCloseIcon className="size-4" />}
    </Button>
  );

  if (collapsed) {
    return (
      <nav aria-label={ariaLabel} data-collapsed="true" className={cn("flex w-12 shrink-0 flex-col items-center gap-1 border-r py-2", className)}>
        {toggle}
        {visible.map((section) => (
          <Button
            key={section.id}
            type="button"
            size="icon-sm"
            variant="ghost"
            aria-label={section.label}
            title={section.label}
            onClick={() => setCollapsed(false)}
          >
            <section.icon className="size-4" />
          </Button>
        ))}
      </nav>
    );
  }

  return (
    <div style={{ width: `${rem}rem` }} className={cn("relative flex min-h-0 shrink-0 border-r", className)}>
    <nav aria-label={ariaLabel} data-collapsed="false" className="flex min-w-0 flex-1 flex-col overflow-y-auto px-2 pb-3">
      <div className="sticky top-0 z-10 -mx-2 flex justify-end bg-card/95 px-2 py-1.5 backdrop-blur">{toggle}</div>
      {visible.map((section) => (
        <section key={section.id} aria-label={section.label} className="mb-1">
          <div className="flex items-center justify-between px-2 pt-2 pb-1">
            <h3 className="text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">{section.label}</h3>
            {section.action ? (
              <Button type="button" size="icon-xs" variant="ghost" aria-label={section.action.label} title={section.action.label} onClick={section.action.onClick}>
                <section.action.icon className="size-3.5" />
              </Button>
            ) : null}
          </div>
          {section.items?.map((item) => (
            <button
              key={item.id}
              type="button"
              aria-pressed={item.active}
              onClick={item.onSelect}
              className={cn(
                "flex h-7 w-full items-center gap-2 rounded-md px-2 text-left text-[13px] text-foreground/90 hover:bg-muted",
                item.active && "bg-primary/15 font-medium text-primary hover:bg-primary/20",
              )}
            >
              {item.marker}
              <span className="min-w-0 flex-1 truncate">{item.label}</span>
              {item.count !== undefined ? <span className="text-xs text-muted-foreground tabular-nums">{item.count}</span> : null}
            </button>
          ))}
          {section.children}
        </section>
      ))}
    </nav>
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={resizeLabel}
        aria-valuemin={SIDEBAR_MIN_REM}
        aria-valuemax={SIDEBAR_MAX_REM}
        aria-valuenow={Math.round(rem)}
        tabIndex={0}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onKeyDown={onKeyDown}
        className={cn("absolute inset-y-0 right-0 z-20 w-1 cursor-col-resize hover:bg-primary/40 focus-visible:bg-primary/60 focus-visible:outline-none", resizing && "bg-primary/60")}
      />
    </div>
  );
}

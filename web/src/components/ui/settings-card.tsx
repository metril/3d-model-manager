import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/** Fixed label column shared by every settings card, so controls line up across cards. */
export const SETTINGS_LABEL_COL = "190px";

/**
 * Card of settings rows. It owns the two-column grid (`190px | 1fr`); `SettingsRow`s are
 * full-width subgrid lines inside it, so each label stays visually tied to its control.
 */
export function SettingsCard({
  title,
  description,
  actions,
  children,
  className,
}: {
  title?: ReactNode;
  description?: ReactNode;
  /** Header-right slot (e.g. a card-level switch or link). */
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section data-slot="settings-card" className={cn("overflow-hidden rounded-xl border bg-card", className)}>
      {title || actions ? (
        <header className="flex items-center justify-between gap-3 border-b px-4 py-3">
          <div className="min-w-0">
            {title ? <h3 className="text-sm font-semibold">{title}</h3> : null}
            {description ? <p className="text-xs text-muted-foreground">{description}</p> : null}
          </div>
          {actions}
        </header>
      ) : null}
      <div className="grid grid-cols-[190px_minmax(0,1fr)] px-4 py-1">{children}</div>
    </section>
  );
}

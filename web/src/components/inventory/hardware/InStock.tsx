import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import type { HardwareHave } from "@/api/types";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { makerName } from "@/lib/hardware";
import { cn } from "@/lib/utils";

/** The whole stock that fits a line; its makers on hover, focus or tap. */
export function InStock({
  have,
  note,
  className,
  children,
}: {
  have: HardwareHave[];
  /** A line under the makers. */
  note?: string;
  className?: string;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const style = cn("whitespace-nowrap tabular-nums text-muted-foreground", className);
  if (!have.length && !note) return <span className={style}>{children}</span>;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          className={cn(
            style,
            "rounded-sm underline decoration-dotted underline-offset-2 focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none",
          )}
          onPointerEnter={(e) => e.pointerType === "mouse" && setOpen(true)}
          onPointerLeave={(e) => e.pointerType === "mouse" && setOpen(false)}
          onFocus={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          onClick={(e) => {
            // Opens, never toggles: focus or hover may have opened it already.
            e.preventDefault();
            setOpen(true);
          }}
        >
          {children}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-auto max-w-72 gap-1" onOpenAutoFocus={(e) => e.preventDefault()} onCloseAutoFocus={(e) => e.preventDefault()}>
        {have.map((h, n) => (
          <span key={n} className="flex justify-between gap-4">
            <span className="min-w-0 break-words">{[makerName(t, h.source), h.material].filter(Boolean).join(", ")}</span>
            <span className="tabular-nums">{h.quantity}</span>
          </span>
        ))}
        {note && <span className="text-xs text-muted-foreground">{note}</span>}
      </PopoverContent>
    </Popover>
  );
}

/** Which printers a new key may reach: every one unless some are ticked. */
import { ChevronDownIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Checkbox } from "@/components/ui/checkbox";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

export function PrinterPick({
  printers,
  value,
  onChange,
  className,
}: {
  printers: { id: number; name: string }[];
  /** Empty: all of them. */
  value: number[];
  onChange: (ids: number[]) => void;
  className?: string;
}) {
  const { t } = useTranslation();
  const chosen = printers.filter((p) => value.includes(p.id));
  const text =
    chosen.length === 0
      ? t("apiKeys.printers.onAll")
      : chosen.length === 1
        ? t("apiKeys.printers.onOne", { name: chosen[0].name })
        : t("apiKeys.printers.onSome", { count: chosen.length });
  const option = (id: string, name: string, checked: boolean, change: (on: boolean) => void) => (
    <label key={id} htmlFor={id} className="grid cursor-pointer grid-cols-[1rem_minmax(0,1fr)] items-start gap-x-2.5 rounded-md p-1.5 hover:bg-muted">
      <Checkbox id={id} className="mt-0.5" checked={checked} onCheckedChange={(v) => change(v === true)} />
      <span className="break-words">{name}</span>
    </label>
  );
  return (
    // Modal: the list traps the focus and scrolls, inside the dialog.
    <Popover modal>
      <PopoverTrigger
        aria-label={`${t("apiKeys.printers.label")}: ${text}`}
        className={cn(
          "flex h-[30px] shrink-0 cursor-pointer items-center gap-1 rounded-lg border border-input bg-card pr-2 pl-2.5 text-left font-normal shadow-elevation-1 outline-none hover:border-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
          className,
        )}
      >
        <span className="min-w-0 flex-1 truncate">{text}</span>
        <ChevronDownIcon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
      </PopoverTrigger>
      <PopoverContent align="end" aria-label={t("apiKeys.printers.label")} className="max-h-60 w-40 gap-0 overflow-y-auto p-1.5">
        {option("api-key-printers-all", t("apiKeys.printers.all"), chosen.length === 0, () => onChange([]))}
        {printers.map((p) =>
          option(`api-key-printer-${p.id}`, p.name, value.includes(p.id), (on) =>
            onChange(on ? [...value, p.id] : value.filter((v) => v !== p.id)),
          ),
        )}
      </PopoverContent>
    </Popover>
  );
}

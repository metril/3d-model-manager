/** Searchable picker for a spool's slicer filament preset id. "" = Auto (the generic id for the
 * material). An id typed that is not in the list is accepted (user/vendor presets). */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { CheckIcon, ChevronsUpDownIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { FILAMENT_PRESETS } from "@/lib/filamentPresets";

export function FilamentPresetField({
  id,
  value,
  onChange,
  disabled,
}: {
  id?: string;
  value: string;
  onChange: (v: string) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const known = FILAMENT_PRESETS.find((p) => p.id === value);
  const label = value ? (known ? `${known.name} (${known.id})` : value) : t("spoolForm.presetAuto");
  const custom = q.trim() && !FILAMENT_PRESETS.some((p) => p.id.toLowerCase() === q.trim().toLowerCase());
  const pick = (v: string) => {
    onChange(v);
    setOpen(false);
  };
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button id={id} type="button" variant="outline" disabled={disabled} className="w-full justify-between font-normal">
          <span className="truncate">{label}</span>
          <ChevronsUpDownIcon className="size-4 opacity-50" />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72 p-0">
        <Command>
          <CommandInput value={q} onValueChange={setQ} placeholder={t("spoolForm.presetSearch")} />
          <CommandList>
            <CommandEmpty>{t("spoolForm.presetNone")}</CommandEmpty>
            <CommandGroup>
              <CommandItem value="auto" onSelect={() => pick("")}>
                {!value ? <CheckIcon className="size-4" /> : <span className="size-4" />}
                {t("spoolForm.presetAuto")}
              </CommandItem>
              {FILAMENT_PRESETS.map((p) => (
                <CommandItem key={p.id} value={`${p.name} ${p.id}`} onSelect={() => pick(p.id)}>
                  {value === p.id ? <CheckIcon className="size-4" /> : <span className="size-4" />}
                  {p.name}
                  <span className="ml-auto text-xs text-muted-foreground">{p.id}</span>
                </CommandItem>
              ))}
              {custom ? (
                <CommandItem value={`use ${q}`} onSelect={() => pick(q.trim())}>
                  {t("spoolForm.presetUse", { id: q.trim() })}
                </CommandItem>
              ) : null}
            </CommandGroup>
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}

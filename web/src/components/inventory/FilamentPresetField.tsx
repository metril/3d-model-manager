/** Searchable picker for a spool's slicer filament preset id. "" = Auto (the generic id for the
 * material). An id typed that is not in the list is accepted (user/vendor presets). */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { CheckIcon, ChevronsUpDownIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useOrcaUserFilaments } from "@/api/orcaslicer";
import { FILAMENT_PRESETS } from "@/lib/filamentPresets";

export function FilamentPresetField({
  id,
  value,
  preset,
  onChange,
  disabled,
}: {
  id?: string;
  value: string;
  /** The exact OrcaSlicer preset name picked (disambiguates presets sharing a filament id). */
  preset?: string;
  onChange: (v: string, preset?: string) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const mine = useOrcaUserFilaments().data ?? [];
  const mineHit = mine.find((p) => p.name === preset && p.filament_id === value) ?? mine.find((p) => p.filament_id === value);
  const known = mineHit ? { name: mineHit.name, id: value } : FILAMENT_PRESETS.find((p) => p.id === value);
  const label = value ? (known ? `${known.name} (${known.id})` : value) : t("spoolForm.presetAuto");
  const custom = q.trim() && !mine.some((p) => p.filament_id.toLowerCase() === q.trim().toLowerCase()) && !FILAMENT_PRESETS.some((p) => p.id.toLowerCase() === q.trim().toLowerCase());
  const pick = (v: string, name?: string) => {
    onChange(v, name);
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
            {mine.length > 0 ? (
              <CommandGroup heading={t("spoolForm.presetMine")}>
                {mine.map((p) => (
                  <CommandItem key={p.filament_id + p.name} value={`${p.name} ${p.filament_id}`} onSelect={() => pick(p.filament_id, p.name)}>
                    {(preset ? preset === p.name : value === p.filament_id) ? <CheckIcon className="size-4" /> : <span className="size-4" />}
                    {p.name}
                    <span className="ml-auto text-xs text-muted-foreground">{p.filament_id}</span>
                  </CommandItem>
                ))}
              </CommandGroup>
            ) : null}
            <CommandGroup>
              <CommandItem value="auto" onSelect={() => pick("")}>
                {!value ? <CheckIcon className="size-4" /> : <span className="size-4" />}
                {t("spoolForm.presetAuto")}
              </CommandItem>
              {FILAMENT_PRESETS.map((p) => (
                <CommandItem key={p.id} value={`${p.name} ${p.id}`} onSelect={() => pick(p.id)}>
                  {value === p.id && !preset ? <CheckIcon className="size-4" /> : <span className="size-4" />}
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

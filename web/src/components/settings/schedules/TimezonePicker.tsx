/** Searchable IANA time-zone picker with a "Server default" entry (value ""). */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { CheckIcon, ChevronsUpDownIcon } from "lucide-react";

import { useTimezones } from "@/api/schedules";
import { Button } from "@/components/ui/button";
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

export function TimezonePicker({
  value,
  serverDefault,
  onChange,
  disabled,
}: {
  value: string;
  serverDefault: string;
  onChange: (v: string) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const zones = useTimezones().data ?? [];
  const label = value || t("schedules.tz.serverDefault", { tz: serverDefault });
  const pick = (v: string) => {
    setOpen(false);
    if (v !== value) onChange(v);
  };
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="outline"
          role="combobox"
          aria-expanded={open}
          aria-label={t("schedules.tz.label")}
          disabled={disabled}
          className="w-full justify-between font-normal sm:w-72"
        >
          <span className="truncate">{label}</span>
          <ChevronsUpDownIcon className="size-4 shrink-0 opacity-50" />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72 p-0" align="start">
        <Command>
          <CommandInput placeholder={t("schedules.tz.search")} />
          <CommandList>
            <CommandEmpty>{t("schedules.tz.none")}</CommandEmpty>
            <CommandGroup>
              <CommandItem value="server default" onSelect={() => pick("")}>
                <CheckIcon className={value === "" ? "size-4" : "size-4 opacity-0"} />
                {t("schedules.tz.serverDefault", { tz: serverDefault })}
              </CommandItem>
              {zones.map((z) => (
                <CommandItem key={z} value={z} onSelect={() => pick(z)}>
                  <CheckIcon className={value === z ? "size-4" : "size-4 opacity-0"} />
                  {z}
                </CommandItem>
              ))}
            </CommandGroup>
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}

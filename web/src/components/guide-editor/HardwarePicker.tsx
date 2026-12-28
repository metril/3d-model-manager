/** "Add" that opens a catalogue search, with a new-entry form and a custom
 * item underneath. */
import { useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { PlusIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useHardwareSearch } from "@/api/hardware";
import type { HardwareOut } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Command, CommandEmpty, CommandInput, CommandItem, CommandList, CommandSeparator } from "@/components/ui/command";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useDebouncedValue } from "@/lib/format";
import { brands } from "@/lib/hardware";
import { NewHardwareDialog } from "./NewHardwareDialog";

export function HardwarePicker({
  onPick,
  onCustom,
  extra,
  label,
}: {
  onPick: (hardware: HardwareOut) => void;
  /** Absent where only catalogue entries make sense. */
  onCustom?: () => void;
  /** Entries already in the guide, listed first. */
  extra?: { id: string; name: string; detail?: string; onPick: () => void }[];
  label?: ReactNode;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [text, setText] = useState("");
  const q = useDebouncedValue(text.trim(), 250);
  const search = useHardwareSearch(q, open);
  const wanted = text.trim().toLowerCase();
  const mine = extra?.filter((e) => e.name.toLowerCase().includes(wanted)) ?? [];
  // cmdk doesn't select results that arrive later: keep the first one picked.
  const first = mine[0] ? `own:${mine[0].id}` : search.data?.items[0] ? `hw:${search.data.items[0].id}` : "";
  const [selected, setSelected] = useState(first);
  const [seen, setSeen] = useState(first);
  if (seen !== first) {
    setSeen(first);
    setSelected(first);
  }
  const trigger = useRef<HTMLButtonElement>(null);
  const pick = (fn: () => void) => () => {
    setOpen(false);
    // Where a dialog that `fn` opens gives the focus back to.
    trigger.current?.focus();
    fn();
  };
  // Else cmdk takes Enter from these buttons and picks the highlighted entry.
  const own = (event: KeyboardEvent) => event.key === "Enter" && event.stopPropagation();

  return (
    <>
      <Popover
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (next) setText("");
        }}
      >
        <PopoverTrigger asChild>
          <Button ref={trigger} type="button" variant="outline">
            <PlusIcon />
            {label ?? t("common.add")}
          </Button>
        </PopoverTrigger>
        <PopoverContent align="end" collisionPadding={8} className="w-[25rem] max-w-[calc(100vw-1rem)] p-0">
          <Command shouldFilter={false} value={selected} onValueChange={setSelected}>
            <CommandInput value={text} onValueChange={setText} placeholder={t("guideEditor.searchHardware")} />
            <CommandList className="max-h-64 p-1">
              {mine.map((e) => (
                <CommandItem key={e.id} value={`own:${e.id}`} onSelect={pick(e.onPick)} className="justify-between data-[selected=true]:bg-primary/15">
                  <span className="min-w-0 break-words">{e.name}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">{e.detail}</span>
                </CommandItem>
              ))}
              {search.data?.items.map((hw) => (
                <CommandItem key={hw.id} value={`hw:${hw.id}`} onSelect={pick(() => onPick(hw))} className="justify-between data-[selected=true]:bg-primary/15">
                  <span className="min-w-0 break-words">{hw.name}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {[hw.standard, brands(hw)].filter(Boolean).join(" · ")}
                  </span>
                </CommandItem>
              ))}
              {search.isError ? (
                <p className="p-3 text-destructive">{t("guideEditor.searchFailed")}</p>
              ) : (
                <CommandEmpty>{search.isFetching ? t("guideEditor.searching") : t("guideEditor.noMatch")}</CommandEmpty>
              )}
            </CommandList>
            <CommandSeparator alwaysRender />
            <div className="p-1">
              <Button type="button" variant="ghost" className="w-full justify-start" onClick={pick(() => setCreating(true))} onKeyDown={own}>
                <PlusIcon />
                {t("guideEditor.newEntry")}
              </Button>
              {onCustom && (
                <Button type="button" variant="ghost" className="w-full justify-start" onClick={pick(onCustom)} onKeyDown={own}>
                  <PlusIcon />
                  {t("guideEditor.customItem")}
                </Button>
              )}
            </div>
          </Command>
        </PopoverContent>
      </Popover>
      {creating && <NewHardwareDialog onClose={() => setCreating(false)} onAdded={onPick} />}
    </>
  );
}

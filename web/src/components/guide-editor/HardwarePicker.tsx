/** "Add" that opens a catalogue search, with a new-entry form and a custom
 * item underneath. A typed size that no entry is comes first. */
import { useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { DownloadIcon, PlusIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { useHardwareSearch, type KindFilterValue } from "@/api/hardware";
import type { HardwareOut } from "@/api/types";
import { KindSelect } from "@/components/inventory/hardware/filters";
import { ImportDialog } from "@/components/inventory/hardware/import/ImportDialog";
import { LoadMore } from "@/components/inventory/hardware/shared";
import { EXAMPLES, useAddSuggestion } from "@/components/inventory/hardware/typed";
import { Button } from "@/components/ui/button";
import { Command, CommandInput, CommandItem, CommandList, CommandSeparator } from "@/components/ui/command";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useDebouncedValue } from "@/lib/format";
import { brands } from "@/lib/hardware";
import { NewHardwareDialog } from "./NewHardwareDialog";

const ITEM = "justify-between data-[selected=true]:bg-primary/15";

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
  const { can } = useAuth();
  const canAdd = can("inventory:write");
  const [open, setOpen] = useState(false);
  const [creating, setCreating] = useState<{ start: object | null } | null>(null);
  const [text, setText] = useState("");
  // Once asked for it stays, with what is ticked.
  const [importing, setImporting] = useState<boolean>();
  const [filter, setFilter] = useState<KindFilterValue>();
  const q = useDebouncedValue(text.trim(), 250);
  const search = useHardwareSearch(q, open, filter);
  const items = search.data?.pages.flatMap((p) => p.items) ?? [];
  const page = search.data?.pages[0];
  const suggested = canAdd ? (page?.suggested ?? []) : [];
  const wanted = text.trim().toLowerCase();
  const mine = extra?.filter((e) => e.name.toLowerCase().includes(wanted)) ?? [];
  const empty = !items.length && !suggested.length && !mine.length;
  const examples = empty && !q && !filter && !search.isFetching && !search.isError;
  // cmdk doesn't select results that arrive later: keep the first one picked.
  const first = suggested.length ? "s:0" : mine[0] ? `own:${mine[0].id}` : items[0] ? `hw:${items[0].id}` : "";
  const [selected, setSelected] = useState(first);
  const [seen, setSeen] = useState(first);
  if (seen !== first) {
    setSeen(first);
    setSelected(first);
  }
  const trigger = useRef<HTMLButtonElement>(null);
  const close = () => {
    setOpen(false);
    // Where a dialog that opens next gives the focus back to.
    trigger.current?.focus();
  };
  const pick = (fn: () => void) => () => {
    close();
    fn();
  };
  const typed = useAddSuggestion((hardware) => {
    close();
    onPick(hardware);
  });
  // Else cmdk takes these keys from the controls below and picks an entry.
  const own = (event: KeyboardEvent) => event.key !== "Escape" && event.stopPropagation();
  const create = () => setCreating({ start: page?.understood ?? null });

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
            <div className="px-1 pt-1">
              <KindSelect aria-label={t("guideEditor.spec.category")} value={filter} onChange={setFilter} onKeyDown={own} />
            </div>
            <CommandList className="max-h-64 p-1">
              {suggested.map((s, i) => (
                <CommandItem key={`s:${s.name}`} value={`s:${i}`} disabled={typed.isPending} onSelect={() => typed.add(s)} className={ITEM}>
                  <span className="min-w-0 break-words">{s.name}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">{t("hardwarePage.addsIt")}</span>
                </CommandItem>
              ))}
              {mine.map((e) => (
                <CommandItem key={e.id} value={`own:${e.id}`} onSelect={pick(e.onPick)} className={ITEM}>
                  <span className="min-w-0 break-words">{e.name}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">{e.detail}</span>
                </CommandItem>
              ))}
              {items.map((hw) => (
                <CommandItem key={hw.id} value={`hw:${hw.id}`} onSelect={pick(() => onPick(hw))} className={ITEM}>
                  <span className="min-w-0 break-words">{hw.name}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {[hw.standard, brands(hw)].filter(Boolean).join(" · ")}
                  </span>
                </CommandItem>
              ))}
              {examples && (
                <>
                  <p className="px-2 py-1.5 text-muted-foreground">{t("hardwarePage.typeASize")}</p>
                  {EXAMPLES.map((x) => (
                    <CommandItem key={x} value={`ex:${x}`} onSelect={() => setText(x)} className={ITEM}>
                      {x}
                    </CommandItem>
                  ))}
                </>
              )}
              {search.isError ? (
                <p className="p-3 text-destructive">{t("guideEditor.searchFailed")}</p>
              ) : (
                empty && !examples && (
                  <p className="py-6 text-center">{search.isFetching ? t("guideEditor.searching") : t("guideEditor.noMatch")}</p>
                )
              )}
              <div onKeyDown={own}>
                <LoadMore more={search.hasNextPage} loading={search.isFetching} failed={search.isError} onMore={() => void search.fetchNextPage()} />
              </div>
            </CommandList>
            <CommandSeparator alwaysRender />
            <div className="p-1">
              {canAdd && (
                <Button type="button" variant="ghost" className="w-full justify-start" onClick={pick(create)} onKeyDown={own}>
                  <PlusIcon />
                  {t("guideEditor.newEntry")}
                </Button>
              )}
              {canAdd && (
                <Button type="button" variant="ghost" className="w-full justify-start" onClick={pick(() => setImporting(true))} onKeyDown={own}>
                  <DownloadIcon />
                  {t("hardwareImport.button")}
                </Button>
              )}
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
      {importing !== undefined && (
        <ImportDialog
          open={importing}
          onClose={() => setImporting(false)}
          // Back to the search, as it was.
          afterClose={() => setOpen(true)}
        />
      )}
      {creating && <NewHardwareDialog start={creating.start} onClose={() => setCreating(null)} onAdded={onPick} />}
    </>
  );
}

import { ROW_LINE } from "@/components/ui/row-line";
import { useRef, useState } from "react";
import { DownloadIcon, PlusIcon, UploadIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { useCatalogue, type KindFilterValue } from "@/api/hardware";
import { RUNNING, useImports } from "@/api/hardwareImports";
import type { HardwareOut } from "@/api/types";
import { NewHardwareDialog } from "@/components/guide-editor/NewHardwareDialog";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Skeleton } from "@/components/ui/skeleton";
import { useDebouncedValue } from "@/lib/format";
import { failure, brands } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { AddStockDialog } from "./AddStockDialog";
import { EntrySheet } from "./EntrySheet";
import { KindSelect, SearchFilter } from "./filters";
import { ExportDialog } from "./import/ExportDialog";
import { ImportDialog } from "./import/ImportDialog";
import { packTitle } from "./import/review";
import { Heading, LoadMore } from "./shared";
import { EXAMPLES, useAddSuggestion } from "./typed";
import { Label } from "@/components/ui/label";

const COLUMNS =
  "grid grid-cols-[1rem_minmax(0,1fr)_5rem] items-center gap-x-2 px-3 @3xl:grid-cols-[1rem_minmax(0,1fr)_8rem_12rem_5rem_5rem]";
const WIDE = "hidden min-w-0 truncate text-muted-foreground @3xl:block";

export function CatalogueList({ part }: { part?: number }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const canWrite = can("inventory:write");
  const [text, setText] = useState("");
  const [filter, setFilter] = useState<KindFilterValue>();
  const [openId, setOpenId] = useState<number | null>(part ?? null);
  const [adding, setAdding] = useState<HardwareOut | null>(null);
  const [creating, setCreating] = useState<{ start: object | null } | null>(null);
  const [importing, setImporting] = useState<{ open: boolean; id: number | null }>();
  const [exporting, setExporting] = useState(false);
  const [ticked, setTicked] = useState<ReadonlySet<number>>(new Set());
  const openImport = (id: number | null = null) => setImporting({ open: true, id });
  // One still going, or waiting to be ticked, is offered again after a reload.
  const unfinished = useImports().data?.find((r) => RUNNING.has(r.state) || r.state === "ready");
  const opener = useRef<HTMLElement | null>(null);
  const q = useDebouncedValue(text.trim(), 300);
  const list = useCatalogue(q, filter);
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const total = list.data?.pages[0]?.total;
  const page = list.data?.pages[0];
  const suggested = canWrite ? (page?.suggested ?? []) : [];
  const newButton = useRef<HTMLButtonElement>(null);
  // The row or button that added a part is gone or away: focus comes back here.
  const openAdded = (hw: HardwareOut) => {
    opener.current = newButton.current;
    setOpenId(hw.id);
  };
  const typed = useAddSuggestion(openAdded);

  return (
    <div className="@container flex flex-col gap-3">
      <div className="flex flex-wrap items-end gap-3">
        <SearchFilter value={text} onChange={setText} />
        <div className="flex w-full flex-col gap-1.5 @md:w-48">
          <Label htmlFor="hardware-category">{t("guideEditor.spec.category")}</Label>
          <KindSelect id="hardware-category" value={filter} onChange={setFilter} />
        </div>
        <div className="ml-auto flex flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => setExporting(true)}>
            <UploadIcon />
            {t("hardwareImport.export.button")}
          </Button>
          {canWrite && (
            <>
              <Button type="button" variant="outline" onClick={() => openImport()}>
                <DownloadIcon />
                {t("hardwareImport.button")}
              </Button>
              <Button ref={newButton} type="button" variant="outline" onClick={() => setCreating({ start: page?.understood ?? null })}>
                <PlusIcon />
                {t("guideEditor.newEntry")}
              </Button>
            </>
          )}
        </div>
      </div>
      {/* One line of fixed height: what comes and goes moves nothing. */}
      <div className="flex h-5 items-center justify-between gap-3 text-sm text-muted-foreground">
        <p role="status" className="shrink-0">
          {total === undefined ? "" : t("hardwarePage.parts", { count: total })}
          {ticked.size > 0 && (
            <>
              {" · "}
              <button type="button" className="underline underline-offset-2" onClick={() => setTicked(new Set())}>
                {t("hardwareImport.export.untick", { count: ticked.size })}
              </button>
            </>
          )}
        </p>
        {canWrite && unfinished && (
          <button type="button" className="min-w-0 truncate underline underline-offset-2" onClick={() => openImport(unfinished.id)}>
            {unfinished.total && unfinished.state !== "ready"
              ? t("hardwareImport.going", { state: t(`hardwareImport.state.${unfinished.state}`), done: unfinished.done, total: unfinished.total })
              : `${t(`hardwareImport.state.${unfinished.state}`)}: ${packTitle(unfinished)}`}
          </button>
        )}
      </div>
      {suggested.map((s) => (
        <div key={s.name} className="flex items-center gap-2 rounded-xl border border-dashed border-border px-3 py-2">
          <span className="min-w-0 flex-1 break-words">{s.name}</span>
          <Button type="button" variant="outline" size="sm" className="w-[110px]" disabled={typed.isPending} aria-label={t("hardwarePage.addNamed", { name: s.name })} onClick={() => typed.add(s)}>
            {t("common.add")}
          </Button>
        </div>
      ))}
      {list.isLoading ? (
        <Skeleton className="h-32 w-full rounded-lg" />
      ) : list.isError && !items.length ? (
        <p role="alert" className="text-destructive">
          {failure(list.error, t("hardwarePage.loadFailed"))}
        </p>
      ) : !items.length && !q && !filter ? (
        <div className="flex flex-col items-center gap-3 py-6 text-center">
          <p className="text-muted-foreground">{t(canWrite ? "hardwarePage.emptyCatalogue" : "hardwarePage.emptyCatalogueRead")}</p>
          {canWrite && (
            <Button type="button" onClick={() => openImport()}>
              <DownloadIcon />
              {t("hardwareImport.button")}
            </Button>
          )}
          {canWrite && (
            <div className="flex flex-wrap justify-center gap-2">
              {EXAMPLES.map((x) => (
                <Button key={x} type="button" variant="outline" size="sm" onClick={() => setText(x)}>
                  {x}
                </Button>
              ))}
            </div>
          )}
        </div>
      ) : !items.length ? (
        suggested.length ? null : <p className="py-4 text-center text-muted-foreground">{t("hardwarePage.noMatch")}</p>
      ) : (
        <div role="table" aria-label={t("hardwarePage.tab.catalogue")} className="overflow-hidden rounded-xl border border-border bg-card">
          <Heading className={COLUMNS}>
            <span role="columnheader" aria-label={t("hardwareImport.export.tickColumn")} />
            <span role="columnheader">{t("hardwarePage.field.part")}</span>
            <span role="columnheader" className={WIDE}>{t("hardwarePage.field.standard")}</span>
            <span role="columnheader" className={WIDE}>{t("hardwarePage.makers")}</span>
            <span role="columnheader" className={cn(WIDE, "text-right")}>{t("hardwarePage.field.mine")}</span>
            <span role="columnheader" />
          </Heading>
          <div>
            {items.map((hw) => (
              <div role="row" key={hw.id} className={cn(COLUMNS, ROW_LINE, "min-h-12 py-1.5")}>
                <span role="cell">
                  <Checkbox
                    checked={ticked.has(hw.id)}
                    aria-label={t("hardwareImport.export.tickNamed", { name: hw.name })}
                    onCheckedChange={(v) =>
                      setTicked((old) => {
                        const next = new Set(old);
                        if (v === true) next.add(hw.id);
                        else next.delete(hw.id);
                        return next;
                      })
                    }
                  />
                </span>
                <span role="cell" className="min-w-0">
                  <button
                    type="button"
                    className="block w-full rounded-sm text-left break-words hover:underline focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
                    onClick={(e) => {
                      opener.current = e.currentTarget;
                      setOpenId(hw.id);
                    }}
                  >
                    {hw.name}
                  </button>
                  <span className="block text-xs break-words text-muted-foreground @3xl:hidden">
                    {[hw.standard, brands(hw), (hw.mine ?? 0) > 0 && t("hardwarePage.mine", { count: hw.mine })].filter(Boolean).join(" · ")}
                  </span>
                </span>
                <span role="cell" className={WIDE}>{hw.standard}</span>
                <span role="cell" className={WIDE} title={brands(hw)}>{brands(hw)}</span>
                <span role="cell" className={cn(WIDE, "text-right tabular-nums")}>{hw.mine || ""}</span>
                <span role="cell">
                  {canWrite && (
                    <Button type="button" variant="outline" size="sm" className="w-full" aria-label={t("hardwarePage.stockNamed", { name: hw.name })} onClick={() => setAdding(hw)}>
                      {t("common.add")}
                    </Button>
                  )}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
      <LoadMore more={list.hasNextPage} loading={list.isFetching} failed={list.isError} onMore={() => void list.fetchNextPage()} />
      {importing && (
        <ImportDialog open={importing.open} start={importing.id} onClose={() => setImporting({ ...importing, open: false })} />
      )}
      {exporting && <ExportDialog ticked={[...ticked]} onClose={() => setExporting(false)} />}
      <EntrySheet opener={opener} id={openId} onClose={() => setOpenId(null)} />
      {adding && <AddStockDialog hardware={adding} onClose={() => setAdding(null)} />}
      {creating && (
        <NewHardwareDialog start={creating.start} onClose={() => setCreating(null)} onAdded={openAdded} />
      )}
    </div>
  );
}

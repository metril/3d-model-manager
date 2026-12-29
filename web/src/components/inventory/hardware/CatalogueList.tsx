import { useMemo, useRef, useState } from "react";
import { DownloadIcon, PlusIcon, SearchIcon, SlidersHorizontalIcon, Trash2Icon, UploadIcon } from "lucide-react";
import { Trans, useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { allHardwareGroups, useExportCount, useHardwareGroups, useHardwareWhole } from "@/api/hardware";
import { RUNNING, useImports } from "@/api/hardwareImports";
import type { HardwareExportMatch, HardwareOut } from "@/api/types";
import { NewHardwareDialog } from "@/components/guide-editor/NewHardwareDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { BAR, BAR_SIZE } from "@/components/ui/bulk-bar";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { FILTERS_REM, useSidebarPrefs, type SidebarPrefs } from "@/hooks/useSidebarPrefs";
import { Skeleton } from "@/components/ui/skeleton";
import { failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { filtersOn, parseLength, type HardwareSearch } from "@/pages/hardwareSearch";
import { AddStockDialog } from "./AddStockDialog";
import { BulkDeleteDialog } from "./BulkDeleteDialog";
import { CatalogueSidebar } from "./CatalogueSidebar";
import { CatalogueGroups } from "./CatalogueGroups";
import { groupId, NOTHING, selected, tickGroups } from "./catalogueSelection";
import { EntrySheet } from "./EntrySheet";
import { ExportDialog } from "./import/ExportDialog";
import { ImportDialog } from "./import/ImportDialog";
import { readKind } from "./kindKey";
import { LoadMore } from "./shared";
import { useAddSuggestion } from "./typed";
import { useDraft } from "@/hooks/useDraft";

/** What fits one page starts with its groups open. */
const ONE_PAGE = 100;

/** The search and filters of an address, as the server takes them. */
function matchOf(search: HardwareSearch): HardwareExportMatch {
  const kind = readKind(search.kind);
  const all: HardwareExportMatch = {
    q: search.q,
    category: kind?.category,
    kind: kind?.kind ?? undefined,
    thread: search.thread,
    head: search.head,
    length_from: parseLength(search.from) ?? undefined,
    length_to: parseLength(search.to) ?? undefined,
    mine: search.mine,
  };
  return Object.fromEntries(Object.entries(all).filter(([, v]) => v !== undefined));
}

export function CatalogueList({
  part,
  search,
  onSearch,
}: {
  part?: number;
  search: HardwareSearch;
  onSearch: (patch: Partial<HardwareSearch>) => void;
}) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const canWrite = can("inventory:write");
  const [openId, setOpenId] = useState<number | null>(part ?? null);
  const [adding, setAdding] = useState<HardwareOut | null>(null);
  const [creating, setCreating] = useState<{ start: object | null } | null>(null);
  const [importing, setImporting] = useState<{ open: boolean; id: number | null }>();
  const [exporting, setExporting] = useState(false);
  const [selection, setSelection] = useState(NOTHING);
  const [deleting, setDeleting] = useState(false);
  const [gathering, setGathering] = useState(false);
  const openImport = (id: number | null = null) => setImporting({ open: true, id });
  // One still going, or waiting to be ticked, is offered again after a reload.
  const unfinished = useImports().data?.find((r) => RUNNING.has(r.state) || r.state === "ready");
  const opener = useRef<HTMLElement | null>(null);
  const match = matchOf(search);
  const signature = JSON.stringify(match);
  const list = useHardwareGroups(match);
  const groups = list.data?.pages.flatMap((p) => p.groups) ?? [];
  const page = list.data?.pages[0];
  const total = page?.total;
  const suggested = canWrite ? (page?.suggested ?? []) : [];
  const narrowed = Object.keys(match).length > 0;
  const searched = Object.keys(match).some((k) => k !== "category" && k !== "kind");
  // A length that cannot be read narrows nothing: not a set to export as "matching".
  const unread = parseLength(search.from) === null || parseLength(search.to) === null;
  const startOpen = searched && total !== undefined && total <= ONE_PAGE && !list.isPlaceholderData;
  // Opened or closed by hand, for the search it was done under.
  const [toggled, setToggled] = useState<{ of: string; groups: Record<string, boolean> }>({ of: signature, groups: {} });
  const byHand = toggled.of === signature ? toggled.groups : {};
  const chosen = selected(selection);
  const ticked = useExportCount(chosen && { ...chosen, files: "none" }).data?.parts;
  const whole = useHardwareWhole(match, startOpen);
  const selectAll = async () => {
    setGathering(true);
    try {
      const all = await allHardwareGroups(match);
      setSelection((old) => tickGroups(old, all, match));
    } catch (e) {
      toast.error(failure(e, t("hardwarePage.loadFailed")));
    } finally {
      setGathering(false);
    }
  };
  const [q, setQ, typing] = useDraft(search.q, (v) => onSearch({ q: v }));
  const from = useDraft(search.from, (v) => onSearch({ from: v }));
  const to = useDraft(search.to, (v) => onSearch({ to: v }));
  // "All" is what the list shows: not while it still shows another search than the one typed.
  const settled = !!total && !list.isPlaceholderData && !typing && !from[2] && !to[2];
  const prefs = useSidebarPrefs("tdmm.hardware.filters", false, FILTERS_REM);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const sheetPrefs = useMemo<SidebarPrefs>(() => ({ collapsed: false, rem: 20, setCollapsed: (c) => c && setFiltersOpen(false), setRem: () => undefined }), []);
  const facets = { search, onSearch, from, to, threads: page?.threads ?? [], kinds: page?.kinds };
  const newButton = useRef<HTMLButtonElement>(null);
  // The row or button that added a part is gone or away: focus comes back here.
  const openAdded = (hw: HardwareOut) => {
    opener.current = newButton.current;
    setOpenId(hw.id);
  };
  const typed = useAddSuggestion(openAdded);

  return (
    <div className="flex items-start gap-4">
      <div className="sticky -top-6 -mt-6 hidden shrink-0 bg-background pt-6 md:block">
        <div className="flex max-h-[calc(100dvh-6.5rem)] overflow-hidden rounded-lg border bg-card/40 has-data-[collapsed=true]:h-auto has-data-[collapsed=true]:overflow-visible has-data-[collapsed=true]:rounded-none has-data-[collapsed=true]:border-0 has-data-[collapsed=true]:bg-transparent">
          <CatalogueSidebar {...facets} prefs={prefs} className="border-r-0" />
        </div>
      </div>
      <div className="min-w-0 flex-1">
        {/* One block sticks, so that the bar sits under the toolbar however tall it is. On a phone only the toolbar does. */}
        <div className="contents md:sticky md:-top-6 md:z-20 md:-mt-6 md:block md:bg-background">
        <div className="sticky -top-6 z-20 -mx-1 -mt-6 bg-background px-1 pt-6 pb-3 md:static md:mt-0">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative min-w-40 flex-1 basis-0 sm:max-w-sm">
              <SearchIcon className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input aria-label={t("hardwarePage.search")} className="pl-8" maxLength={200} placeholder={t("hardwarePage.searchExample")} value={q} onChange={(e) => setQ(e.target.value)} />
            </div>
            <div className="md:hidden">
              <Sheet open={filtersOpen} onOpenChange={setFiltersOpen}>
                <SheetTrigger asChild>
                  <Button type="button" variant="outline">
                    <SlidersHorizontalIcon /> {t("library.filters")}
                    {filtersOn(search) > 0 && <Badge variant="secondary">{filtersOn(search)}</Badge>}
                  </Button>
                </SheetTrigger>
                <SheetContent side="left" className="w-80 max-w-[85vw] p-0">
                  <SheetHeader className="sr-only">
                    <SheetTitle>{t("library.filters")}</SheetTitle>
                    <SheetDescription>{t("hardwarePage.narrow")}</SheetDescription>
                  </SheetHeader>
                  <CatalogueSidebar {...facets} prefs={sheetPrefs} className="!w-full border-r-0" />
                </SheetContent>
              </Sheet>
            </div>
            <div className="grid w-full grid-cols-3 gap-2 max-[359px]:[&_svg]:hidden sm:ml-auto sm:flex sm:w-auto">
            {canWrite && unfinished && (
              <Button type="button" variant="outline" onClick={() => openImport(unfinished.id)}>
                <DownloadIcon /> {t(RUNNING.has(unfinished.state) ? "hardwarePage.viewImport" : "hardwarePage.finishImport")}
              </Button>
            )}
            <Button type="button" variant="outline" onClick={() => setExporting(true)}>
              <UploadIcon /> {t("hardwareImport.export.button")}
            </Button>
            {canWrite && (
              <>
                {!unfinished && (
                  <Button type="button" variant="outline" onClick={() => openImport()}>
                    <DownloadIcon /> {t("hardwareImport.button")}
                  </Button>
                )}
                <Button ref={newButton} type="button" onClick={() => setCreating({ start: page?.understood ?? null })}>
                  <PlusIcon /> {t("hardwarePage.newPart")}
                </Button>
              </>
            )}
            </div>
          </div>
        </div>
        {/* What is ticked stays within reach under a search that finds nothing. */}
        {(!!groups.length || chosen) && (
          <div className={cn("rounded-t-xl border bg-card", !groups.length && "mb-3 rounded-b-xl")}>
            <div role="toolbar" aria-label={t("hardwarePage.selection")} className={cn("flex h-12 items-center gap-2 rounded-t-xl px-2 sm:px-3 max-[359px]:[&_svg]:hidden", chosen && "bg-primary/10")}>
              <Button type="button" size="sm" variant="outline" className={BAR} disabled={gathering || unread || !settled} onClick={() => void selectAll()}>
                {t("hardwarePage.selectAll")}
              </Button>
              <p role="status" className="min-w-0 flex-1 truncate px-1 text-sm font-semibold tabular-nums">
                {chosen ? (ticked === undefined ? "" : <Trans i18nKey="hardwarePage.ticked" count={ticked} components={{ word: <span className="max-sm:sr-only" /> }} />) : total === undefined ? "" : t("hardwarePage.parts", { count: total })}
              </p>
              {chosen && (
                <>
                  <Button type="button" size="sm" variant="outline" className={BAR} onClick={() => setSelection(NOTHING)}>{t("hardwarePage.clear")}</Button>
                  {canWrite && (
                    <Button type="button" size="sm" variant="destructive" className={BAR_SIZE} onClick={() => setDeleting(true)}>
                      <Trash2Icon /> {t("common.delete")}
                    </Button>
                  )}
                </>
              )}
            </div>
          </div>
        )}
        </div>
        <div className="flex min-w-0 flex-col gap-3">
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
      ) : list.isError && !groups.length ? (
        <p role="alert" className="text-destructive">
          {failure(list.error, t("hardwarePage.loadFailed"))}
        </p>
      ) : !groups.length && !narrowed ? (
        <div className="flex flex-col items-center gap-3 py-6 text-center">
          <p className="text-muted-foreground">{t(canWrite ? "hardwarePage.emptyCatalogue" : "hardwarePage.emptyCatalogueRead")}</p>
          {canWrite && (
            <Button type="button" onClick={() => openImport()}>
              <DownloadIcon />
              {t("hardwareImport.button")}
            </Button>
          )}
        </div>
      ) : !groups.length ? (
        suggested.length ? null : <p className="py-4 text-center text-muted-foreground">{t("hardwarePage.noMatch")}</p>
      ) : (
        <CatalogueGroups
          groups={groups}
          isOpen={(g) => byHand[groupId(g)] ?? startOpen}
          onToggle={(g) => setToggled({ of: signature, groups: { ...byHand, [groupId(g)]: !(byHand[groupId(g)] ?? startOpen) } })}
          match={match}
          selection={selection}
          onSelection={setSelection}
          onOpen={(hw, from) => {
            opener.current = from;
            setOpenId(hw.id);
          }}
          onStock={canWrite ? setAdding : undefined}
          whole={startOpen ? { items: whole.data?.items, isError: whole.isError, error: whole.error } : undefined}
        />
      )}
          <LoadMore more={list.hasNextPage} loading={list.isFetching} failed={list.isError} onMore={() => void list.fetchNextPage()} />
        </div>
      </div>
      {importing && (
        <ImportDialog open={importing.open} start={importing.id} onClose={() => setImporting({ ...importing, open: false })} />
      )}
      {deleting && chosen && (
        <BulkDeleteDialog
          chosen={chosen}
          focusAfter={newButton}
          onClose={() => setDeleting(false)}
          onDone={() => {
            setSelection(NOTHING);
            setDeleting(false);
          }}
        />
      )}
      {exporting && <ExportDialog selected={chosen} match={narrowed && !unread ? match : null} onClose={() => setExporting(false)} />}
      <EntrySheet opener={opener} id={openId} onClose={() => setOpenId(null)} />
      {adding && <AddStockDialog hardware={adding} onClose={() => setAdding(null)} />}
      {creating && (
        <NewHardwareDialog start={creating.start} onClose={() => setCreating(null)} onAdded={openAdded} />
      )}
    </div>
  );
}

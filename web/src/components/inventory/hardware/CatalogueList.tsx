import { useCallback, useRef, useState } from "react";
import { DownloadIcon, PlusIcon, UploadIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { allHardwareGroups, useExportCount, useHardwareGroups, useHardwareWhole } from "@/api/hardware";
import { RUNNING, useImports } from "@/api/hardwareImports";
import type { HardwareExportMatch, HardwareOut } from "@/api/types";
import { NewHardwareDialog } from "@/components/guide-editor/NewHardwareDialog";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { parseLength, type HardwareSearch } from "@/pages/hardwareSearch";
import { AddStockDialog } from "./AddStockDialog";
import { BulkDeleteDialog } from "./BulkDeleteDialog";
import { CatalogueFilters, KindNav } from "./CatalogueFilters";
import { CatalogueGroups } from "./CatalogueGroups";
import { groupId, NOTHING, selected, tickGroups } from "./catalogueSelection";
import { EntrySheet } from "./EntrySheet";
import { ExportDialog } from "./import/ExportDialog";
import { ImportDialog } from "./import/ImportDialog";
import { packTitle } from "./import/review";
import { readKind } from "./kindKey";
import { LoadMore } from "./shared";
import { useAddSuggestion } from "./typed";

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

/** Where the kinds stay while the list scrolls: under the filters where those stay too. */
function useBelowFilters() {
  const [style, setStyle] = useState<React.CSSProperties>({ top: 0 });
  const ref = useCallback((node: HTMLElement | null) => {
    const view = node?.ownerDocument.defaultView;
    const scroller = node?.closest("main");
    if (!node || !view?.ResizeObserver || !scroller) return;
    const observer = new view.ResizeObserver(() => {
      const padding = parseFloat(view.getComputedStyle(scroller).paddingTop) || 0;
      // The whole block where it is pinned, else the search alone.
      const pinned = view.getComputedStyle(node).position === "sticky" ? node : search;
      const held = pinned?.offsetHeight || padding;
      setStyle({ top: held - padding, maxHeight: scroller.clientHeight - held });
    });
    const search = node.querySelector<HTMLElement>(".hw-search");
    if (search) observer.observe(search);
    observer.observe(node);
    observer.observe(scroller);
    return () => observer.disconnect();
  }, []);
  return [ref, style] as const;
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
  const [filtersRef, navStyle] = useBelowFilters();
  const newButton = useRef<HTMLButtonElement>(null);
  // The row or button that added a part is gone or away: focus comes back here.
  const openAdded = (hw: HardwareOut) => {
    opener.current = newButton.current;
    setOpenId(hw.id);
  };
  const typed = useAddSuggestion(openAdded);

  return (
    <div className="@container flex flex-col gap-3">
      <div className="flex flex-wrap justify-end gap-2">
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
      {/* Stays in view while the list scrolls: all of it where there is room, else the search alone. */}
      <div ref={filtersRef} className="hw-filters">
        <CatalogueFilters search={search} onSearch={onSearch} threads={page?.threads ?? []} kinds={page?.kinds} />
        {/* One line of fixed height: what comes and goes moves nothing. */}
        <div className="col-span-full flex h-5 w-full items-center gap-3 text-sm whitespace-nowrap text-muted-foreground">
          <p role="status" className="min-w-0 truncate">
            {total !== undefined && (
              // Where there is no room, what is ticked says more than the total.
              <span className={chosen ? "hidden @md:inline" : undefined}>
                {t("hardwarePage.parts", { count: total })}
                {chosen && ticked !== undefined && " · "}
              </span>
            )}
            {chosen && ticked !== undefined && (
              <button type="button" className="underline underline-offset-2" aria-label={t("hardwareImport.export.untick", { count: ticked })} onClick={() => setSelection(NOTHING)}>
                <span className="@md:hidden">{t("hardwarePage.clearTicked", { count: ticked })}</span>
                <span className="hidden @md:inline">{t("hardwareImport.export.untick", { count: ticked })}</span>
              </button>
            )}
          </p>
          {!!total && !unread && !list.isPlaceholderData && (
            <button
              type="button"
              className="shrink-0 underline underline-offset-2 disabled:opacity-50"
              disabled={gathering}
              aria-label={t("hardwarePage.selectAllMatching", { count: total })}
              onClick={() => void selectAll()}
            >
              <span className="@md:hidden">{t("hardwarePage.selectAll")}</span>
              <span className="hidden @md:inline">{t("hardwarePage.selectAllMatching", { count: total })}</span>
            </button>
          )}
          {canWrite && chosen && (
            <button type="button" className="shrink-0 text-destructive underline underline-offset-2" onClick={() => setDeleting(true)}>
              {t("common.delete")}
            </button>
          )}
          {canWrite && unfinished && (
            <button
              type="button"
              className={cn("ml-auto min-w-0 truncate underline underline-offset-2", chosen && "hidden @md:block")}
              onClick={() => openImport(unfinished.id)}
            >
              {unfinished.total && unfinished.state !== "ready"
                ? t("hardwareImport.going", { state: t(`hardwareImport.state.${unfinished.state}`), done: unfinished.done, total: unfinished.total })
                : `${t(`hardwareImport.state.${unfinished.state}`)}: ${packTitle(unfinished)}`}
            </button>
          )}
        </div>
      </div>
      <div className="grid grid-cols-[minmax(0,1fr)] gap-3 @2xl:grid-cols-[11rem_minmax(0,1fr)]">
        <KindNav value={search.kind} counted={page?.kinds} style={navStyle} onChange={(kind) => onSearch({ kind, head: undefined })} />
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

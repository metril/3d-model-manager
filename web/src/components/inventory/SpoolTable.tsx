/**
 * Spool inventory list in the inventory pages' layout: filters, search and
 * actions, a count row that is also the selection bar, and the table with a remaining-grams bar per row, a muted
 * low-stock badge, resolved printer/AMS slot (or "Ext" for the external
 * spool sentinel), and a row click that opens the detail `Sheet`
 * (`SpoolsPage` owns that sheet; this component only reports the click).
 */
import { useMemo, useState } from "react";
import { Trans, useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { useBulkSpoolAction, useExportCsv, useLocations } from "@/api/spoolAdmin";
import { useSpools } from "@/api/spools";
import { BulkEditDialog } from "@/components/inventory/BulkEditDialog";
import { ChangeOwnerDialog } from "@/components/inventory/ChangeOwnerDialog";
import { CsvImportDialog } from "@/components/inventory/CsvImportDialog";
import { LabelsDialog } from "@/components/inventory/LabelsDialog";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { usePrinters } from "@/api/printers";
import { useUndoDelete } from "@/hooks/useUndoDelete";
import { ApiError } from "@/api/client";
import type { BulkResult, MaterialKind, SpoolOut } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { FilamentChip } from "@/components/ui/filament-chip";
import { BAR, BAR_SIZE } from "@/components/ui/bulk-bar";
import { FilterSidebar, type SidebarSection } from "@/components/ui/filter-sidebar";
import { ListLayout } from "@/components/ui/list-layout";
import { FilterSelect } from "@/components/ui/filter-select";
import { OverflowMenu } from "@/components/ui/overflow-menu";
import { BoxIcon, DownloadIcon, DropletsIcon, EyeIcon, MapPinIcon, PlusIcon, ShapesIcon, UploadIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatDateTime, useDebouncedValue } from "@/lib/format";
import { amsSlotLabel, EXTERNAL_UNIT } from "@/lib/amsSlot";
import { canEditItem, skippedNotOwner, withSkipped } from "@/lib/permissions";
import { driedDetail } from "@/lib/spoolDried";

const ALL = "all";
const BULK_CAP = 500;
const LABEL_CAP = 300;
const MATERIAL_KINDS: MaterialKind[] = ["PLA", "PETG", "ABS", "ASA", "TPU", "Resin", "Other"];

function slotLabel(spool: SpoolOut, printerName: (id: number) => string): string {
  if (!spool.slot) return "—";
  const label = amsSlotLabel(spool.slot.ams_unit, spool.slot.slot);
  if (spool.slot.ams_unit === EXTERNAL_UNIT) return label;
  return `${printerName(spool.slot.printer_id)} · ${label}`;
}

function RemainingBar({ spool }: { spool: SpoolOut }) {
  const { t } = useTranslation();
  const remaining = Math.max(0, spool.remaining_g);
  const fraction = spool.label_weight_g > 0 ? Math.min(1, remaining / spool.label_weight_g) : 0;
  return (
    <div className="flex items-center gap-2">
      <div className="h-1.5 w-16 overflow-hidden rounded bg-muted">
        <div
          className="h-1.5 rounded bg-primary"
          style={{ width: `${fraction * 100}%` }}
        />
      </div>
      <span className="font-mono text-xs tabular-nums">{Math.round(remaining)} g</span>
      {spool.low_stock ? (
        <Badge variant="secondary" className="shrink-0">
          {t("spoolTable.low")}
        </Badge>
      ) : null}
    </div>
  );
}

export function SpoolTable({
  onOpen,
  onAdd,
  initialLowStock = false,
}: {
  onAdd: () => void;
  onOpen: (spool: SpoolOut) => void;
  initialLowStock?: boolean;
}) {
  const [q, setQ] = useState("");
  const [materialType, setMaterialType] = useState<string>(ALL);
  const [lowStockOnly, setLowStockOnly] = useState(initialLowStock);
  const [needsDrying, setNeedsDrying] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [locationFilter, setLocationFilter] = useState<string>(ALL);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [bulkOpen, setBulkOpen] = useState(false);
  const [labelsOpen, setLabelsOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const filtered =
    q.trim() !== "" || materialType !== ALL || locationFilter !== ALL || lowStockOnly || needsDrying || showArchived;
  const { t } = useTranslation();
  const { can } = useAuth();
  const isAdmin = can("admin");
  const [ownerOpen, setOwnerOpen] = useState(false);
  const canWrite = can("inventory:write");
  const locations = useLocations();
  const exportCsv = useExportCsv();
  const archiveAction = useBulkSpoolAction(showArchived ? "restore" : "archive");
  const deleteAction = useBulkSpoolAction("delete");
  // A single spool deletes with Undo (request delayed); several keep the count-confirm.
  const undo = useUndoDelete<number>({
    commit: async (keys) => {
      const res = await deleteAction.mutateAsync(keys);
      const skipped = skippedNotOwner(res);
      if (skipped) toast.info(t("ownership.skipped", { count: skipped }));
    },
    undoLabel: t("common.undo"),
    onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("spoolTable.deleteFailed")),
  });

  const debouncedQ = useDebouncedValue(q, 300);
  const spoolsQuery = useSpools({
    archived: showArchived,
    low_stock: lowStockOnly ? true : undefined,
    material_type: materialType === ALL ? undefined : materialType,
    needs_drying: needsDrying || undefined,
    q: debouncedQ || undefined,
  });
  const printers = usePrinters();
  const printerName = useMemo(() => {
    const byId = new Map((printers.data ?? []).map((p) => [p.id, p.name]));
    return (id: number) => byId.get(id) ?? `Printer ${id}`;
  }, [printers.data]);

  const allSpools = spoolsQuery.data ?? [];
  const spools = allSpools
    .filter((sp) => !undo.hidden.has(sp.id))
    .filter((sp) => locationFilter === ALL || String(sp.location_id ?? "") === locationFilter);
  const ids = spools.filter((sp) => selected.has(sp.id)).map((sp) => sp.id);
  // Others' spools can be selected (labels, export); changes apply to the rest.
  const editable = spools.filter((sp) => selected.has(sp.id) && canEditItem(sp)).length;
  const others = ids.length - editable;
  const allChecked = spools.length > 0 && ids.length === spools.length;
  const someChecked = ids.length > 0 && !allChecked;

  function toggle(id: number, on: boolean) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }
  function toggleAll(on: boolean) {
    setSelected(on ? new Set(spools.map((sp) => sp.id)) : new Set());
  }
  const clear = () => setSelected(new Set());
  const overBulkCap = ids.length > BULK_CAP;
  const overLabelCap = ids.length > LABEL_CAP;
  function report(res: BulkResult, key: string) {
    const failed = res.results.find((r) => !r.ok && r.code !== "not_owner");
    if (failed) toast.error(failed.error ?? t("spoolAdmin.toolbar.actionFailed"));
    const count = res.results.filter((r) => r.ok).length;
    toast.success(withSkipped(t, t(key, { count }), skippedNotOwner(res)));
    clear();
  }
  function runArchive() {
    archiveAction.mutate(ids, {
      onSuccess: (res) => report(res, showArchived ? "spoolAdmin.toolbar.restored" : "spoolAdmin.toolbar.archived"),
    });
  }
  function runDelete() {
    deleteAction.mutate(ids, { onSuccess: (res) => report(res, "spoolAdmin.toolbar.deleted") });
  }

  const filtersOn = [materialType !== ALL, locationFilter !== ALL, lowStockOnly, needsDrying, showArchived].filter(Boolean).length;
  const sections: SidebarSection[] = [
    {
      id: "material",
      label: t("spoolAdmin.f.material"),
      icon: ShapesIcon,
      children: (
        <FilterSelect
          label={t("spoolAdmin.f.material")}
          value={materialType === ALL ? "" : materialType}
          onChange={(v) => setMaterialType(v || ALL)}
          options={[["", t("spoolTable.anyMaterial")], ...MATERIAL_KINDS.map((k): [string, string] => [k, k])]}
        />
      ),
    },
    {
      id: "location",
      label: t("spoolAdmin.f.location"),
      icon: MapPinIcon,
      children: (
        <FilterSelect
          label={t("spoolAdmin.f.location")}
          value={locationFilter === ALL ? "" : locationFilter}
          onChange={(v) => setLocationFilter(v || ALL)}
          options={[["", t("spoolTable.anyLocation")], ...(locations.data ?? []).map((l): [string, string] => [String(l.id), l.name])]}
        />
      ),
    },
    {
      id: "stock",
      label: t("spoolTable.stock"),
      icon: BoxIcon,
      children: (
        <FilterSelect
          label={t("spoolTable.stock")}
          value={lowStockOnly ? "low" : ""}
          onChange={(v) => setLowStockOnly(v === "low")}
          options={[["", t("spoolTable.allSpools")], ["low", t("spoolTable.lowStock")]]}
        />
      ),
    },
    {
      id: "drying",
      label: t("spoolTable.drying"),
      icon: DropletsIcon,
      children: (
        <FilterSelect
          label={t("spoolTable.drying")}
          value={needsDrying ? "needs" : ""}
          onChange={(v) => setNeedsDrying(v === "needs")}
          options={[["", t("spoolTable.allSpools")], ["needs", t("spoolTable.needsDrying")]]}
        />
      ),
    },
    {
      id: "show",
      label: t("spoolTable.show"),
      icon: EyeIcon,
      children: (
        <FilterSelect
          label={t("spoolTable.show")}
          value={showArchived ? "archived" : ""}
          onChange={(v) => setShowArchived(v === "archived")}
          options={[["", t("spoolTable.inUse")], ["archived", t("spoolTable.archived")]]}
        />
      ),
    },
  ];

  const chosen = ids.length > 0;
  const canChange = canWrite && editable > 0;
  const removeSelected = () => {
    if (ids.length === 1) {
      undo.remove(ids, t("spoolAdmin.toolbar.deletedOne"));
      clear();
    } else setDeleteOpen(true);
  };
  const actions = [
    { id: "edit", label: t("common.edit"), show: canChange, off: overBulkCap, run: () => setBulkOpen(true) },
    { id: "archive", label: showArchived ? t("spoolAdmin.toolbar.restore") : t("spoolAdmin.toolbar.archive"), show: canChange, off: archiveAction.isPending || overBulkCap, run: runArchive },
    { id: "labels", label: t("spoolAdmin.toolbar.labels"), show: true, off: overLabelCap, run: () => setLabelsOpen(true) },
    { id: "owner", label: t("spoolAdmin.toolbar.owner"), show: isAdmin, off: overBulkCap, run: () => setOwnerOpen(true) },
    { id: "delete", label: t("spoolAdmin.toolbar.delete"), show: canChange, off: overBulkCap, run: removeSelected, destructive: true },
  ].filter((a) => a.show);
  const skipped = canWrite ? others : 0;
  const cap = overBulkCap ? "bulk" : overLabelCap ? "labels" : null;
  const note = [
    cap === "bulk" ? t("spoolAdmin.toolbar.maxShort", { max: BULK_CAP }) : cap === "labels" ? t("spoolAdmin.toolbar.labelsMaxShort", { max: LABEL_CAP }) : "",
    skipped > 0 ? t("spoolAdmin.toolbar.skippedShort", { n: skipped }) : "",
  ].filter(Boolean).join(" · ");
  const noteFull = [
    cap === "bulk" ? t("spoolAdmin.toolbar.capBulk", { max: BULK_CAP }) : cap === "labels" ? t("spoolAdmin.toolbar.capLabels", { max: LABEL_CAP }) : "",
    skipped > 0 ? t("ownership.willSkip", { count: skipped }) : "",
  ].filter(Boolean).join(" ");

  const header = (
    <div className="@container rounded-t-xl border bg-card">
      <div role="toolbar" aria-label={t("spoolAdmin.toolbar.label")} className={cn("flex h-12 items-center gap-2 rounded-t-xl px-2 sm:px-3", chosen && "bg-primary/10")}>
        <Button type="button" size="sm" variant="outline" className={BAR} disabled={!spools.length} onClick={() => toggleAll(true)}>
          {t("spoolAdmin.toolbar.selectAllShort")}
        </Button>
        <div className="min-w-0 flex-1 sm:px-1">
          <p role="status" className="truncate text-sm leading-5 font-semibold tabular-nums">
            {chosen ? <Trans i18nKey="spoolAdmin.toolbar.ticked" count={ids.length} components={{ word: <span className="max-sm:sr-only" /> }} /> : spoolsQuery.data ? t("spoolAdmin.count", { count: spools.length }) : ""}
          </p>
          {chosen && note ? (
            <p className="relative truncate text-xs leading-4 text-muted-foreground" title={noteFull}>
              <span aria-hidden>{note}</span>
              <span className="sr-only">{noteFull}</span>
            </p>
          ) : null}
        </div>
        {chosen && (
          <>
            <div className="hidden items-center gap-2 @4xl:flex">
              {actions.map((a) => (
                <Button key={a.id} type="button" size="sm" variant={a.destructive ? "destructive" : "outline"} className={a.destructive ? BAR_SIZE : BAR} disabled={a.off} onClick={a.run}>
                  {a.label}
                </Button>
              ))}
            </div>
            <div className="@4xl:hidden">
              <OverflowMenu size="sm" variant="outline" triggerClassName={BAR} groups={[{ label: noteFull || undefined, items: actions.map((a) => ({ id: a.id, label: a.label, disabled: a.off, destructive: a.destructive, onSelect: a.run })) }]} />
            </div>
            <Button type="button" size="sm" variant="outline" className={BAR} onClick={clear}>
              {t("spoolAdmin.toolbar.clear")}
            </Button>
          </>
        )}
      </div>
    </div>
  );

  return (
    <>
      <ListLayout
      filtersOn={filtersOn}
      sidebar={(prefs, className) => (
        <FilterSidebar title={t("library.filters")} fields filtersOn={filtersOn} sections={sections} prefs={prefs} ariaLabel={t("library.filters")} collapseLabel={t("library.collapseFilters")} expandLabel={t("library.expandFilters")} resizeLabel={t("library.resizeFilters")} className={className} />
      )}
      prefsKey="tdmm.spools.filters"
      search={q}
      onSearch={setQ}
      searchLabel={t("spoolTable.search")}
      placeholder={t("spoolTable.searchPlaceholder")}
      actions={
        <>
          <Button type="button" variant="outline" disabled={exportCsv.isPending} onClick={() => exportCsv.mutate()}>
            <UploadIcon className="max-sm:hidden" /> {t("spoolAdmin.toolbar.exportCsv")}
          </Button>
          {canWrite ? (
            <>
              <Button type="button" variant="outline" onClick={() => setImportOpen(true)}>
                <DownloadIcon className="max-sm:hidden" /> {t("spoolAdmin.toolbar.importCsv")}
              </Button>
              <Button type="button" onClick={onAdd}>
                <PlusIcon className="max-sm:hidden" /> {t("spoolsPage.add")}
              </Button>
            </>
          ) : null}
        </>
      }
      header={header}
      pinHeader={chosen}
    >
      {spoolsQuery.isLoading ? (
        <Skeleton className="h-32 w-full rounded-lg" />
      ) : spoolsQuery.isError ? (
        <p role="alert" className="p-4 text-sm text-destructive">
          {spoolsQuery.error instanceof ApiError ? spoolsQuery.error.detail : t("spoolTable.loadFailed")}
        </p>
      ) : spools.length === 0 ? (
        <p className="py-4 text-center text-sm text-muted-foreground">
          {t(filtered ? "spoolTable.none" : "spoolTable.empty")}
        </p>
      ) : (
        <Table className="[&_td]:px-1.5 [&_th]:px-1.5">
          <TableHeader>
            <TableRow>
              <TableHead className="w-8">
                <Checkbox
                  aria-label={t("spoolAdmin.toolbar.selectAll")}
                  checked={allChecked ? true : someChecked ? "indeterminate" : false}
                  onCheckedChange={(c) => toggleAll(c === true)}
                />
              </TableHead>
              <TableHead />
              <TableHead>{t("spoolAdmin.f.material")}</TableHead>
              <TableHead>{t("spoolTable.remaining")}</TableHead>
              <TableHead>{t("spoolAdmin.f.location")}</TableHead>
              <TableHead>{t("spoolTable.slot")}</TableHead>
              <TableHead>{t("spoolTable.lastUsed")}</TableHead>
              <TableHead>{t("spoolTable.lastDried")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {spools.map((spool) => (
              <TableRow
                key={spool.id}
                className="cursor-pointer"
                onClick={() => onOpen(spool)}
                tabIndex={0}
                role="button"
                onKeyDown={(e) => {
                  if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {
                    e.preventDefault();
                    onOpen(spool);
                  }
                }}
              >
                <TableCell onClick={(e) => e.stopPropagation()}>
                  <Checkbox
                    aria-label={t("spoolAdmin.toolbar.selectRow", { name: `${spool.material_type} ${spool.color_name ?? ""}`.trim() })}
                    checked={selected.has(spool.id)}
                    onCheckedChange={(c) => toggle(spool.id, c === true)}
                  />
                </TableCell>
                <TableCell>
                  <FilamentChip color={spool.color_hex ?? undefined} />
                </TableCell>
                <TableCell>
                  <div className="flex flex-col">
                    <span className="font-medium text-foreground">
                      {spool.material_type}
                      {spool.brand ? <span className="text-muted-foreground"> · {spool.brand}</span> : null}
                    </span>
                    {spool.color_name ? (
                      <span className="text-xs text-muted-foreground">{spool.color_name}</span>
                    ) : null}
                  </div>
                </TableCell>
                <TableCell>
                  <div className="flex items-center gap-2">
                    <RemainingBar spool={spool} />
                    {spool.spoolman_id != null ? (
                      <Badge variant="outline" className="shrink-0" title={t("spoolTable.spoolmanId", { id: spool.spoolman_id })}>
                        {t("spoolTable.spoolman")}
                      </Badge>
                    ) : null}
                  </div>
                </TableCell>
                <TableCell className="text-muted-foreground">{spool.location ?? "—"}</TableCell>
                <TableCell className="min-w-24 font-mono text-xs md:whitespace-normal">{slotLabel(spool, printerName)}</TableCell>
                <TableCell className="text-muted-foreground md:whitespace-normal"><span className="md:block md:w-[6.5rem]">{formatDateTime(spool.last_used_at)}</span></TableCell>
                <TableCell className="text-muted-foreground md:whitespace-normal" title={driedDetail(spool)}>
                  <span className="md:block md:w-[6.5rem]">{formatDateTime(spool.last_dried_at)}</span>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </ListLayout>

      <BulkEditDialog ids={ids} open={bulkOpen} onOpenChange={setBulkOpen} onDone={clear} />
      {isAdmin ? <ChangeOwnerDialog ids={ids} open={ownerOpen} onOpenChange={setOwnerOpen} onDone={clear} /> : null}
      <LabelsDialog ids={ids} open={labelsOpen} onOpenChange={setLabelsOpen} />
      <CsvImportDialog open={importOpen} onOpenChange={setImportOpen} />
      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title={t("spoolAdmin.toolbar.deleteTitle", { count: editable })}
        description={
          others > 0
            ? `${t("spoolAdmin.toolbar.deleteDesc")} ${t("ownership.willSkip", { count: others })}`
            : t("spoolAdmin.toolbar.deleteDesc")
        }
        confirmLabel={t("spoolAdmin.toolbar.delete")}
        destructive
        onConfirm={runDelete}
      />
    </>
  );
}

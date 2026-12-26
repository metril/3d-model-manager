/**
 * T4: the Batches tab on the queue page -- table with progress, create/edit
 * dialog (`sm:max-w-lg`), Dispatch / Ungroup / Delete row actions and a
 * detail drawer listing the batch's queue entries (`GET /queue?batch_id=`).
 */
import { ChevronDownIcon, ChevronRightIcon, Trash2Icon } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { ApiError } from "@/api/client";
import { useModelSearchQuery } from "@/api/library";
import { usePrinters } from "@/api/printers";
import {
  useBatches,
  useCreateBatch,
  useDeleteBatch,
  useDispatchBatch,
  usePatchBatch,
  useQueue,
  useUngroupBatch,
} from "@/api/queue";
import type { Batch, BatchIn, BatchPatch } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { QueueStateChip } from "@/pages/QueuePage";
import { SchedulingFields } from "@/components/print/SchedulingSection";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DialogClose, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { DenseHeader, DenseRow, type DenseColumn } from "@/components/ui/dense-row";
import { SplitButton } from "@/components/ui/split-button";
import type { OverflowItem } from "@/components/ui/overflow-menu";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { nativeSelectClass } from "@/components/ui/native-select";
import { EMPTY_VALUE, useDebouncedValue } from "@/lib/format";
import type { TFunction } from "i18next";
import { draftToFields, EMPTY_SCHEDULE, type ScheduleDraft } from "@/lib/schedule";

export function BatchProgressBar({ batch }: { batch: Batch }) {
  const { t } = useTranslation();
  const p = batch.progress;
  const total = Math.max(p.total, 1);
  const label = t("queueSched.batches.progress", {
    done: p.done,
    failed: p.failed,
    skipped: p.skipped,
    waiting: p.waiting,
    total: p.total,
  });
  const seg = (n: number, cls: string, key: string) =>
    n > 0 ? <div key={key} data-seg={key} className={cls} style={{ width: `${(n / total) * 100}%` }} /> : null;
  return (
    <div
      role="img"
      aria-label={label}
      title={label}
      className="flex h-2 w-40 overflow-hidden rounded-full bg-muted"
    >
      {seg(p.done, "bg-state-finished", "done")}
      {seg(p.failed, "bg-destructive", "failed")}
      {seg(p.skipped, "bg-warning", "skipped")}
    </div>
  );
}

interface PlateRow {
  plate: string;
  qty: string;
}

function BatchDialog({
  open,
  onOpenChange,
  batch,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  batch: Batch | null;
}) {
  const { t } = useTranslation();
  const printers = usePrinters();
  const create = useCreateBatch();
  const patch = usePatchBatch();
  const editing = batch != null;
  const structural = !editing || batch.status === "draft";

  const [name, setName] = useState("");
  const [query, setQuery] = useState("");
  const [modelId, setModelId] = useState<number | null>(null);
  const [modelName, setModelName] = useState("");
  const [quantity, setQuantity] = useState("1");
  const [printerId, setPrinterId] = useState("");
  const [due, setDue] = useState("");
  const [notes, setNotes] = useState("");
  const [plates, setPlates] = useState<PlateRow[]>([]);
  const [sched, setSched] = useState<ScheduleDraft>(EMPTY_SCHEDULE);
  const [error, setError] = useState<string | null>(null);
  const search = useModelSearchQuery(useDebouncedValue(query, 300));

  const [seenOpen, setSeenOpen] = useState<{ open: boolean; batch: Batch | null } | null>(null);
  if (seenOpen === null || seenOpen.open !== open || seenOpen.batch !== batch) {
    setSeenOpen({ open, batch });
    if (open) {
      setName(batch?.name ?? "");
      setQuery("");
      setModelId(batch?.model_id ?? null);
      setModelName(batch?.model_id != null ? `#${batch.model_id}` : "");
      setQuantity(String(batch?.quantity ?? 1));
      setPrinterId(batch?.printer_id != null ? String(batch.printer_id) : "");
      setDue(batch?.due_date ?? "");
      setNotes(batch?.notes ?? "");
      setPlates(Object.entries(batch?.plate_targets ?? {}).map(([plate, qty]) => ({ plate, qty: String(qty) })));
      setSched(EMPTY_SCHEDULE);
      setError(null);
    }
  }


  const pending = create.isPending || patch.isPending;
  // Dirty = form state differs from what the effect above seeds on open.
  const dirty =
    JSON.stringify([name, query, modelId, quantity, printerId, due, notes, plates, sched]) !==
    JSON.stringify([
      batch?.name ?? "",
      "",
      batch?.model_id ?? null,
      String(batch?.quantity ?? 1),
      batch?.printer_id != null ? String(batch.printer_id) : "",
      batch?.due_date ?? "",
      batch?.notes ?? "",
      Object.entries(batch?.plate_targets ?? {}).map(([plate, qty]) => ({ plate, qty: String(qty) })),
      EMPTY_SCHEDULE,
    ]);

  function plateTargets(): Record<string, number> {
    const out: Record<string, number> = {};
    for (const r of plates) {
      const p = Number(r.plate);
      const q = Number(r.qty);
      if (Number.isInteger(p) && p >= 1 && Number.isInteger(q) && q >= 1) out[String(p)] = q;
    }
    return out;
  }

  function submit() {
    const qty = Number(quantity);
    if (!name.trim()) return setError(t("queueSched.batches.nameRequired"));
    if (!Number.isInteger(qty) || qty < 1 || qty > 500) return setError(t("queueSched.batches.qtyRange"));
    if (!editing && modelId == null) return setError(t("queueSched.batches.needSource"));
    setError(null);
    const done = (msg: string) => () => {
      toast.success(msg);
      onOpenChange(false);
    };
    if (editing) {
      const body: BatchPatch = { name: name.trim(), notes, due_date: due || null };
      if (structural) {
        body.quantity = qty;
        body.plate_targets = plateTargets();
        body.printer_id = printerId ? Number(printerId) : null;
      }
      patch.mutate({ batchId: batch.id, body }, { onSuccess: done(t("queueSched.batches.saved")) });
      return;
    }
    const body: BatchIn = {
      name: name.trim(),
      model_id: modelId,
      quantity: qty,
      printer_id: printerId ? Number(printerId) : null,
      due_date: due || null,
      notes,
      plate_targets: plateTargets(),
      ...draftToFields(sched),
    };
    create.mutate(body, { onSuccess: done(t("queueSched.batches.created")) });
  }

  return (
    <FormDialog open={open} onOpenChange={onOpenChange} dirty={dirty} busy={pending} className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{editing ? t("queueSched.batches.editTitle") : t("queueSched.batches.createTitle")}</DialogTitle>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1.5">
            <Label htmlFor="batch-name">{t("queueSched.batches.name")}</Label>
            <Input id="batch-name" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          {!editing ? (
            <div className="space-y-1.5">
              <Label htmlFor="batch-model">{t("queueSched.batches.source")}</Label>
              {modelId != null ? (
                <div className="flex items-center gap-2 text-sm">
                  <Badge variant="secondary">{modelName}</Badge>
                  <button type="button" className="text-xs underline" onClick={() => setModelId(null)}>
                    {t("queueSched.batches.edit")}
                  </button>
                </div>
              ) : (
                <>
                  <Input
                    id="batch-model"
                    placeholder={t("queueSched.batches.searchModel")}
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                  />
                  <ul className="max-h-32 overflow-y-auto text-sm">
                    {(search.data?.items ?? []).map((m) => (
                      <li key={m.id}>
                        <button
                          type="button"
                          className="w-full rounded px-2 py-1 text-left hover:bg-muted"
                          onClick={() => {
                            setModelId(m.id);
                            setModelName(m.name);
                          }}
                        >
                          {m.name}
                        </button>
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          ) : null}
          <div className="flex flex-wrap gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="batch-qty">{t("queueSched.batches.quantity")}</Label>
              <Input
                id="batch-qty"
                type="number"
                min={1}
                max={500}
                className="w-24"
                disabled={!structural}
                value={quantity}
                onChange={(e) => setQuantity(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="batch-printer">{t("queueSched.batches.printer")}</Label>
              <select
                id="batch-printer"
                className={cn(nativeSelectClass, "w-44")}
                disabled={!structural}
                value={printerId}
                onChange={(e) => setPrinterId(e.target.value)}
              >
                <option value="">{t("queueSched.batches.anyPrinter")}</option>
                {(printers.data ?? []).map((p) => (
                  <option key={p.id} value={String(p.id)}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="batch-due">{t("queueSched.batches.dueDate")}</Label>
              <Input id="batch-due" type="date" className="w-40" value={due} onChange={(e) => setDue(e.target.value)} />
            </div>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="batch-notes">{t("queueSched.batches.notes")}</Label>
            <Textarea id="batch-notes" rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label>{t("queueSched.batches.plateTargets")}</Label>
            <p className="text-xs text-muted-foreground">{t("queueSched.batches.plateTargetsHint")}</p>
            {plates.map((r, i) => (
              <div key={i} className="flex items-center gap-2">
                <Input
                  aria-label={t("queueSched.batches.plate")}
                  type="number"
                  min={1}
                  className="w-20"
                  disabled={!structural}
                  value={r.plate}
                  onChange={(e) => setPlates(plates.map((x, j) => (j === i ? { ...x, plate: e.target.value } : x)))}
                />
                <span>x</span>
                <Input
                  aria-label={t("queueSched.batches.quantity")}
                  type="number"
                  min={1}
                  className="w-20"
                  disabled={!structural}
                  value={r.qty}
                  onChange={(e) => setPlates(plates.map((x, j) => (j === i ? { ...x, qty: e.target.value } : x)))}
                />
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={!structural}
                  onClick={() => setPlates(plates.filter((_, j) => j !== i))}
                >
                  {t("queueSched.preheat_card.remove")}
                </Button>
              </div>
            ))}
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={!structural}
              onClick={() => setPlates([...plates, { plate: String(plates.length + 1), qty: "1" }])}
            >
              {t("queueSched.batches.addPlate")}
            </Button>
          </div>
          {!editing ? (
            <div className="space-y-2">
              <Label>{t("queueSched.batches.defaults")}</Label>
              <SchedulingFields draft={sched} onChange={setSched} idPrefix="batch-sched" />
            </div>
          ) : null}
          {error ? (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          ) : null}
        </div>
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="outline">
              {t("queueSched.edit.cancel")}
            </Button>
          </DialogClose>
          <Button type="button" disabled={pending} onClick={submit}>
            {t("queueSched.batches.save")}
          </Button>
        </DialogFooter>
    </FormDialog>
  );
}

function BatchDetailSheet({ batchId, onClose }: { batchId: number | null; onClose: () => void }) {
  const { t } = useTranslation();
  const entries = useQueue({ includeDone: true, batchId, enabled: batchId != null });
  const batches = useBatches();
  const batch = (batches.data ?? []).find((b) => b.id === batchId);
  return (
    <Sheet open={batchId != null} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-md">
        <SheetHeader>
          <SheetTitle>{batch?.name ?? t("queueSched.batches.details")}</SheetTitle>
          <SheetDescription>{t("queueSched.batches.entries")}</SheetDescription>
        </SheetHeader>
        <div className="space-y-2 px-4 pb-4">
          {batch ? <BatchProgressBar batch={batch} /> : null}
          {(entries.data ?? []).length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("queueSched.batches.noEntries")}</p>
          ) : (
            <ul className="divide-y divide-border">
              {(entries.data ?? []).map((e) => (
                <li key={e.id} className="flex items-center justify-between gap-2 py-2 text-sm">
                  <span className="truncate">{e.file_name ?? e.model?.name ?? `#${e.id}`}</span>
                  <QueueStateChip state={e.state ?? "waiting"} lastError={e.last_error} />
                </li>
              ))}
            </ul>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

/** Shared by rows (`b` set) and the header (`b` null). */
const BATCH_SLOT = "w-32";

function batchColumns(t: TFunction, b: Batch | null): DenseColumn[] {
  const label = (k: string) => t(`queueSched.batches.cols.${k}`);
  return [
    {
      key: "status",
      label: label("status"),
      node: b ? (
        <Badge variant="outline" className="max-w-full truncate">
          {t(`queueSched.batches.status.${b.status}`)}
        </Badge>
      ) : null,
      from: "md",
      align: "start",
      className: "w-24",
    },
    { key: "qty", label: label("qty"), node: b ? `${b.progress.done}/${b.quantity}` : null, from: "lg", className: "w-14" },
    { key: "progress", label: label("progress"), node: b ? <BatchProgressBar batch={b} /> : null, from: "2xl", align: "start", className: "w-40" },
    { key: "due", label: label("due"), node: b ? (b.due_date ?? EMPTY_VALUE) : null, from: "3xl", className: "mr-2 w-24" },
  ];
}

function BatchRow({
  batch: b,
  canReview,
  dispatchPending,
  onOpen,
  onDispatch,
  onEdit,
  onUngroup,
  onDelete,
}: {
  batch: Batch;
  canReview: boolean;
  dispatchPending: boolean;
  onOpen: () => void;
  onDispatch: () => void;
  onEdit: () => void;
  onUngroup: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const source =
    b.model_name ??
    b.file_name ??
    (b.model_id != null
      ? t("queueSched.batches.modelId", { id: b.model_id })
      : b.file_id != null
        ? t("queueSched.batches.fileId", { id: b.file_id })
        : EMPTY_VALUE);
  const needsPrinter =
    b.status === "draft" && !!(b.options as { printer_deleted?: boolean } | null | undefined)?.printer_deleted;
  // One primary per status; Edit and Delete live in the menu (Edit is primary only when nothing else is).
  const primary = needsPrinter
    ? { label: t("queuePage.choosePrinterShort"), run: onEdit, disabled: false }
    : b.status === "draft"
      ? { label: t("queueSched.batches.dispatch"), run: onDispatch, disabled: dispatchPending }
      : b.status === "active"
        ? { label: t("queueSched.batches.ungroup"), run: onUngroup, disabled: false }
        : { label: t("queueSched.batches.edit"), run: onEdit, disabled: false };
  const items: OverflowItem[] = [];
  if (primary.run !== onEdit) items.push({ id: "edit", label: t("queueSched.batches.edit"), onSelect: onEdit });
  const drawerFields: [string, string][] = [
    [t("queueSched.batches.cols.status"), t(`queueSched.batches.status.${b.status}`)],
    [t("queueSched.batches.cols.source"), source],
    [t("queueSched.batches.cols.qty"), String(b.quantity)],
    [t("queueSched.batches.cols.due"), b.due_date ?? EMPTY_VALUE],
  ];
  return (
    <DenseRow
      expander={
        <button
          type="button"
          aria-expanded={open}
          aria-label={t(open ? "queuePage.hideDetails" : "queuePage.showDetails", { name: b.name })}
          className="text-muted-foreground hover:text-foreground"
          onClick={() => setOpen((v) => !v)}
        >
          {open ? <ChevronDownIcon className="size-4" /> : <ChevronRightIcon className="size-4" />}
        </button>
      }
      name={
        <button type="button" className="max-w-full truncate hover:underline" onClick={onOpen}>
          {b.name}
        </button>
      }
      nameTitle={b.name}
      meta={needsPrinter ? <Badge variant="outline" className="border-warning text-warning">{t("queuePage.printerDeleted")}</Badge> : null}
      columns={batchColumns(t, b)}
      trailingWidth={canReview ? BATCH_SLOT : undefined}
      trailing={
        canReview ? (
          <SplitButton
            fill
            primaryLabel={primary.label}
            onPrimary={primary.run}
            primaryDisabled={primary.disabled}
            menuAriaLabel={t("common.moreActions")}
            groups={[
              { items },
              { items: [{ id: "delete", label: t("queueSched.batches.delete"), icon: Trash2Icon, destructive: true, onSelect: onDelete }] },
            ]}
          />
        ) : null
      }
      below={
        open ? (
          <dl className="grid grid-cols-[repeat(auto-fill,minmax(10rem,1fr))] gap-x-6 gap-y-2 border-t border-border/50 bg-muted/30 px-3 py-2 pl-10 text-xs">
            {drawerFields.map(([k, v]) => (
              <div key={k} className="min-w-0">
                <dt className="text-muted-foreground uppercase">{k}</dt>
                <dd className="truncate text-sm">{v}</dd>
              </div>
            ))}
            {b.notes ? (
              <div className="col-span-full">
                <dt className="text-muted-foreground uppercase">{t("queueSched.batches.notes")}</dt>
                <dd className="text-sm">{b.notes}</dd>
              </div>
            ) : null}
          </dl>
        ) : null
      }
    />
  );
}

export function BatchesPanel({ openBatchId = null }: { openBatchId?: number | null }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const batches = useBatches();
  const dispatch = useDispatchBatch();
  const ungroup = useUngroupBatch();
  const del = useDeleteBatch();
  const [dialog, setDialog] = useState<{ batch: Batch | null } | null>(null);
  const [detail, setDetail] = useState<number | null>(openBatchId);
  const [noFit, setNoFit] = useState<{ batch: Batch; names: string[] } | null>(null);
  const [confirm, setConfirm] = useState<{ kind: "delete" | "ungroup"; batch: Batch } | null>(null);
  const canReview = can("queue:review");

  const [seenOpenBatchId, setSeenOpenBatchId] = useState(openBatchId);
  if (seenOpenBatchId !== openBatchId) {
    setSeenOpenBatchId(openBatchId);
    setDetail(openBatchId);
  }

  function dispatchBatch(batch: Batch, force = false) {
    dispatch.mutate(
      { batchId: batch.id, force },
      {
        onSuccess: () => toast.success(t("queueSched.batches.dispatched")),
        onError: (e) => {
          if (e instanceof ApiError && e.code === "does_not_fit") {
            setNoFit({ batch, names: (e.files ?? []).map((f) => f.name) });
          } else err(e);
        },
      },
    );
  }

  function err(e: unknown) {
    toast.error(e instanceof ApiError ? e.detail : t("queueSched.batches.requestFailed"));
  }

  if (batches.isLoading) return <Skeleton className="h-48 w-full rounded-lg" />;
  const rows = batches.data ?? [];

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold">{t("queueSched.batches.title")}</h2>
        {canReview ? (
          <Button type="button" size="sm" onClick={() => setDialog({ batch: null })}>
            {t("queueSched.batches.create")}
          </Button>
        ) : null}
      </div>
      {rows.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted-foreground">{t("queueSched.batches.empty")}</p>
      ) : (
        <div className="@container/files overflow-hidden rounded-lg border border-border">
          <DenseHeader
            expander
            nameLabel={t("queueSched.batches.cols.name")}
            columns={batchColumns(t, null)}
            trailingWidth={canReview ? BATCH_SLOT : undefined}
          />
          <ul>
          {rows.map((b) => (
            <BatchRow
              key={b.id}
              batch={b}
              canReview={canReview}
              dispatchPending={dispatch.isPending}
              onOpen={() => setDetail(b.id)}
              onDispatch={() => dispatchBatch(b)}
              onEdit={() => setDialog({ batch: b })}
              onUngroup={() => setConfirm({ kind: "ungroup", batch: b })}
              onDelete={() => setConfirm({ kind: "delete", batch: b })}
            />
          ))}
          </ul>
        </div>
      )}

      <BatchDialog open={dialog != null} onOpenChange={(o) => !o && setDialog(null)} batch={dialog?.batch ?? null} />
      <BatchDetailSheet batchId={detail} onClose={() => setDetail(null)} />
      <ConfirmDialog
        open={noFit != null}
        onOpenChange={(o) => !o && setNoFit(null)}
        title={t("queueSched.batches.noFitTitle")}
        description={t("queueSched.batches.noFit", {
          n: noFit?.names.length ?? 0,
          m: noFit?.names.length ?? 0,
          names: noFit?.names.join(", ") ?? "",
        })}
        confirmLabel={t("queueSched.batches.queueAnyway")}
        destructive
        onConfirm={() => {
          if (!noFit) return;
          const { batch } = noFit;
          setNoFit(null);
          dispatchBatch(batch, true);
        }}
      />
      <ConfirmDialog
        open={confirm != null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title={confirm?.kind === "delete" ? t("queueSched.batches.deleteTitle") : t("queueSched.batches.ungroupTitle")}
        description={confirm?.kind === "delete" ? t("queueSched.batches.deleteBody") : t("queueSched.batches.ungroupBody")}
        confirmLabel={confirm?.kind === "delete" ? t("queueSched.batches.delete") : t("queueSched.batches.ungroup")}
        destructive={confirm?.kind === "delete"}
        onConfirm={() => {
          if (!confirm) return;
          const { kind, batch } = confirm;
          setConfirm(null);
          if (kind === "delete") del.mutate(batch.id, { onSuccess: () => toast.success(t("queueSched.batches.deleted")), onError: err });
          else ungroup.mutate(batch.id, { onSuccess: () => toast.success(t("queueSched.batches.ungrouped")), onError: err });
        }}
      />
    </div>
  );
}

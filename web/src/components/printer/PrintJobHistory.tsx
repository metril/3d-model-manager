/**
 * Print history: archived runs (`GET /archives`) with printer/result filters.
 * A row opens `RunDetailSheet`; the list polls while any run is still
 * pulling artifacts off the printer (`archivesRefetchInterval`).
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { archiveThumbnailUrl, useArchives } from "@/api/archives";
import { ApiError } from "@/api/client";
import { usePrinters } from "@/api/printers";
import type { ArchiveOut, ArchiveResult } from "@/api/types";
import { CompareBar } from "@/components/print/ArchiveCompareDialog";
import { useRunSelection } from "@/components/print/useRunSelection";
import { RunDetailSheet } from "@/components/print/RunDetailSheet";
import { useSetEntityTags } from "@/api/tags";
import { EntityTags } from "@/components/tags/EntityTags";
import { TagPicker } from "@/components/tags/TagPicker";
import { TagFilter } from "@/components/tags/TagFilter";
import { EMPTY_TAG_FILTER, type TagFilterValue } from "@/components/tags/tagFilter";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { DenseHeader, DenseRow, type DenseColumn } from "@/components/ui/dense-row";
import { ratingLabel, resultBadge, runCol } from "@/components/print/runColumns";
import { EMPTY_VALUE, formatCost, formatDateTime, humanizeDuration, printerLabel } from "@/lib/format";
import type { TFunction } from "i18next";

const RESULTS: ArchiveResult[] = ["completed", "failed", "canceled", "stopped"];
const ALL = "all";

/** One column set for rows and header (`run` null = header only), so they cannot drift apart. */
function historyColumns(t: TFunction, run: ArchiveOut | null, showPrinter: boolean): DenseColumn[] {
  const label = (k: string) => t(`printJobHistory.col.${k}`);
  const cols: DenseColumn[] = [
    runCol("result", label("result"), run ? resultBadge(run.result, t(`resultStatus.${run.result}`, { defaultValue: run.result })) : null),
  ];
  if (showPrinter) cols.push(runCol("printer", label("printer"), (run && printerLabel(run.printer_name, run.printer_id == null)) || EMPTY_VALUE, { title: (run && printerLabel(run.printer_name, run.printer_id == null)) || undefined }));
  cols.push(
    runCol("runs", label("runs"), run ? String(run.run_count ?? 1) : null),
    runCol("rating", label("rating"), run ? ratingLabel(t, run) : null),
    runCol("filament", label("filament"), run?.run?.filament_g != null ? `${run.run.filament_g} g` : EMPTY_VALUE),
    runCol("cost", label("cost"), run?.run ? formatCost(run.run.total_cost) : EMPTY_VALUE),
    runCol("duration", label("duration"), run?.duration_s != null ? humanizeDuration(run.duration_s) : EMPTY_VALUE),
    runCol("finished", label("finished"), run ? formatDateTime(run.finished_at ?? run.created_at) : null),
  );
  return cols;
}

const TAG_SLOT = "w-8";

/** Add/remove tags without opening the row (the picker toggles, so a ticked tag is removed). */
function RunTagPicker({ run }: { run: ArchiveOut }) {
  const setTags = useSetEntityTags();
  const refs = run.tag_refs ?? [];
  return (
    <span onClick={(e) => e.stopPropagation()}>
      <TagPicker value={refs} onChange={(next) => setTags.mutate({ target: { kind: "archive", id: run.id }, refs: next })} />
    </span>
  );
}

function RunRow({
  run,
  onOpen,
  selected,
  onToggle,
  showPrinter,
}: {
  showPrinter: boolean;
  run: ArchiveOut;
  onOpen: () => void;
  selected: boolean;
  onToggle: () => void;
}) {
  const { t } = useTranslation();
  const name = run.model_name ?? run.subtask_name ?? t("runDetail.runId", { id: run.id });
  return (
    <DenseRow
      selected={selected}
      liProps={{ onClick: onOpen, className: "cursor-pointer" }}
      leading={
        <span onClick={(e) => e.stopPropagation()}>
          <Checkbox checked={selected} onCheckedChange={onToggle} aria-label={t("archiveX.compare.select", { name })} />
        </span>
      }
      thumb={
        run.has_thumbnail ? <img src={archiveThumbnailUrl(run.id)} alt="" className="size-8 rounded object-cover" /> : <span className="size-8 bg-muted" />
      }
      name={
        <button
          type="button"
          className="max-w-full truncate text-left hover:underline"
          onClick={(e) => {
            e.stopPropagation();
            onOpen();
          }}
        >
          {name}
        </button>
      }
      nameTitle={showPrinter && run.printer_name ? `${name} · ${printerLabel(run.printer_name, run.printer_id == null)}` : name}
      meta={
        run.tag_refs?.length ? (
          <span className="hidden items-center @2xl/files:flex">
            <EntityTags readOnly className="flex-nowrap" maxVisible={2} target={{ kind: "archive", id: run.id }} tags={run.tag_refs} />
          </span>
        ) : null
      }
      columns={historyColumns(t, run, showPrinter)}
      hoverWidth={TAG_SLOT}
      hoverFrom="md"
      hoverActions={<RunTagPicker run={run} />}
    />
  );
}

export function PrintJobHistory({
  printerId: fixedPrinterId,
  date,
  onClearDate,
}: { printerId?: number; date?: string; onClearDate?: () => void } = {}) {
  const { t } = useTranslation();
  const selection = useRunSelection();
  const [printerId, setPrinterId] = useState<number | undefined>();
  const [result, setResult] = useState<ArchiveResult | undefined>();
  const [openId, setOpenId] = useState<number | null>(null);
  const printers = usePrinters();
  const effectivePrinterId = fixedPrinterId ?? printerId;
  const [tagFilter, setTagFilter] = useState<TagFilterValue>(EMPTY_TAG_FILTER);
  const archives = useArchives({
    printerId: effectivePrinterId,
    result,
    tags: tagFilter.tags.length ? tagFilter.tags : undefined,
    tagMode: tagFilter.tags.length > 1 ? tagFilter.mode : undefined,
    ...(date ? { from: date, to: date } : {}) });
  const rows = archives.data;

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("printJobHistory.title")}</CardTitle>
        <CardDescription>{t("printJobHistory.subtitle")}</CardDescription>
        <div className="flex flex-wrap gap-2 pt-2">
          {fixedPrinterId == null ? (
            <Select
              aria-label={t("printJobHistory.printerFilter")}
              value={printerId != null ? String(printerId) : ALL}
              onValueChange={(v) => setPrinterId(v === ALL ? undefined : Number(v))}
            >
              <SelectTrigger aria-label={t("printJobHistory.printerFilter")} className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL}>{t("printJobHistory.allPrinters")}</SelectItem>
                {(printers.data ?? []).map((p) => (
                  <SelectItem key={p.id} value={String(p.id)}>
                    {p.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : null}
          <Select
            aria-label={t("printJobHistory.resultFilter")}
            value={result ?? ALL}
            onValueChange={(v) => setResult(v === ALL ? undefined : (v as ArchiveResult))}
          >
            <SelectTrigger aria-label={t("printJobHistory.resultFilter")} className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>{t("printJobHistory.allResults")}</SelectItem>
              {RESULTS.map((r) => (
                <SelectItem key={r} value={r}>
                  {t(`resultStatus.${r}`, { defaultValue: r })}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <TagFilter value={tagFilter} onChange={setTagFilter} countKey="archives" />
          {date ? (
            <Button size="sm" variant="secondary" onClick={onClearDate}>
              {t("archiveX.calendar.clearDate", { date })}
            </Button>
          ) : null}
          <CompareBar selection={selection} />
        </div>
      </CardHeader>
      <CardContent>
        {archives.isLoading ? (
          <Skeleton className="h-32 w-full rounded-lg" />
        ) : archives.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {archives.error instanceof ApiError ? archives.error.detail : t("printJobHistory.loadError")}
          </p>
        ) : !rows || rows.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">{t("printJobHistory.empty")}</p>
        ) : (
          <div className="@container/files min-w-0 overflow-hidden rounded-lg border border-border">
            <DenseHeader leading thumb nameLabel={t("printJobHistory.col.name")} columns={historyColumns(t, null, fixedPrinterId == null)} hoverWidth={TAG_SLOT} hoverFrom="md" />
            <ul>
            {rows.map((run) => (
              <RunRow
                key={run.id}
                run={run}
                showPrinter={fixedPrinterId == null}
                onOpen={() => setOpenId(run.id)}
                selected={selection.ids.includes(run.id)}
                onToggle={() => selection.toggle(run.id)}
              />
            ))}
            </ul>
          </div>
        )}
      </CardContent>
      <RunDetailSheet archiveId={openId} onOpenChange={(open) => !open && setOpenId(null)} />
    </Card>
  );
}

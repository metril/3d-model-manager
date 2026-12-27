/** Archived run detail: artifacts, per-tray estimate, costs, and rating. */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { archiveFileUrl, archiveSnapshotUrl, archiveThumbnailUrl, useArchive, useArchiveVerdict, usePatchRun } from "@/api/archives";
import { useAuth } from "@/api/auth";
import { ApiError } from "@/api/client";
import type { ArchiveOut, PrintEntry } from "@/api/types";
import { ArchiveRuns, RunCountBadge } from "@/components/print/ArchiveRuns";
import { ArchiveToolpath } from "@/components/print/ArchiveToolpath";
import { ArchiveEditor, PhotoGallery } from "@/components/print/ArchiveExtras";
import { LinkModelDialog } from "@/components/print/LinkModelDialog";
import { SourceFiles } from "@/components/print/SourceFiles";
import { TimelapseEditorDialog } from "@/components/print/TimelapseEditorDialog";
import { RunRating } from "@/components/print/RunRating";
import { PrintDialog } from "@/components/print/PrintDialog";
import { TimelapsePlayer } from "@/components/print/TimelapsePlayer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FilamentChip } from "@/components/ui/filament-chip";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EntityTags } from "@/components/tags/EntityTags";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { canRateArchive, readOnlyText } from "@/lib/permissions";
import { archiveRating } from "@/lib/rating";
import { formatCost, formatDateTime, humanizeDuration, printerLabel } from "@/lib/format";

const FETCH_NOTE: Record<string, string> = {
  pending: "runDetail.fetch.pending",
  missing: "runDetail.fetch.missing",
  error: "runDetail.fetch.error",
};

function CostRow({ label, value, strong }: { label: string; value: number | null | undefined; strong?: boolean }) {
  return (
    <div className={`flex justify-between ${strong ? "font-medium" : ""}`}>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="font-mono tabular-nums">{formatCost(value)}</dd>
    </div>
  );
}

/** Verdict + failure reason + actual grams. The fields are keyed on the stored values, so a rating
 * changed elsewhere (dashboard, dialog, another tab) replaces what is shown here. */
function Rating({ archive, canRate, canEditRun }: { archive: ArchiveOut; canRate: boolean; canEditRun: boolean }) {
  const { t } = useTranslation();
  const rating = archiveRating(archive);
  const run = archive.run;
  const source = archive.user_verdict_source;
  return (
    <section className="space-y-3">
      {/* Nothing to ask when the print is unrated and someone else's. */}
      <div className={canRate || archive.user_verdict ? "flex items-center justify-between gap-3" : "hidden"}>
        <div className="min-w-0 text-xs text-muted-foreground">
          {archive.user_verdict ? (
            <>
              {t("archiveX.verdict.via", { source: t(`archiveX.verdict.sources.${source ?? "api"}`) })}
              {archive.verdict_at ? ` · ${formatDateTime(archive.verdict_at)}` : ""}
            </>
          ) : (
            t("archiveX.verdict.question")
          )}
        </div>
        <RunRating archive={archive} wide />
      </div>
      {rating === "bad" && canRate ? (
        <FailureReason key={run?.failure_reason ?? ""} archive={archive} initial={run?.failure_reason ?? ""} />
      ) : rating === "bad" && run?.failure_reason ? (
        <p className="text-muted-foreground">{t("runDetail.reasonLine", { reason: run.failure_reason })}</p>
      ) : null}
      {canEditRun && run ? <ActualGrams key={run.filament_g ?? ""} run={run} /> : null}
    </section>
  );
}

function FailureReason({ archive, initial }: { archive: ArchiveOut; initial: string }) {
  const { t } = useTranslation();
  const verdict = useArchiveVerdict(true);
  const [reason, setReason] = useState(initial);
  const save = () =>
    verdict.mutate(
      { id: archive.id, verdict: "bad", source: "card", failure_reason: reason.trim() || null },
      {
        onSuccess: () => toast.success(t("archiveX.verdict.reasonSaved")),
        onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("archiveX.verdict.saveFailed")),
      },
    );
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor="run-failure-reason">{t("runDetail.failureReason")}</Label>
      <div className="flex gap-2">
        <Input id="run-failure-reason" value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
        <Button className="self-center" disabled={verdict.isPending || reason.trim() === initial.trim()} onClick={save}>
          {t("runDetail.save")}
        </Button>
      </div>
    </div>
  );
}

function ActualGrams({ run }: { run: PrintEntry }) {
  const { t } = useTranslation();
  const patch = usePatchRun(true);
  const [grams, setGrams] = useState(run.filament_g != null ? String(run.filament_g) : "");
  const value = grams.trim() === "" ? NaN : Number(grams);
  return (
    <div className="flex items-end gap-2">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="run-actual-grams">{t("runDetail.actualGrams")}</Label>
        <Input
          id="run-actual-grams"
          type="number"
          min={0}
          step="0.1"
          value={grams}
          onChange={(e) => setGrams(e.target.value)}
          className="w-32 font-mono tabular-nums"
        />
      </div>
      <Button
        variant="outline"
        disabled={patch.isPending || !Number.isFinite(value) || value < 0}
        onClick={() =>
          patch.mutate(
            { id: run.id, patch: { filament_g: value } },
            {
              onSuccess: () => toast.success(t("archiveX.verdict.gramsSaved")),
              onError: (e) => toast.error(e instanceof ApiError ? e.detail : t("archiveX.verdict.saveFailed")),
            },
          )
        }
      >
        {t("runDetail.saveGrams")}
      </Button>
    </div>
  );
}

function Body({ archive, onDeleted }: { archive: ArchiveOut; onDeleted: () => void }) {
  const { t } = useTranslation();
  const [tlOpen, setTlOpen] = useState(false);
  const { data: me, can } = useAuth();
  const [reprintOpen, setReprintOpen] = useState(false);
  const [linkOpen, setLinkOpen] = useState(false);
  const run = archive.run;
  // Editing the run's grams is owner/admin only on the server (`PATCH /prints`); rating follows `require_writer`.
  const canEditRun =
    run != null &&
    can("library:write") &&
    (can("admin") || (me != null && (archive.created_by_user_id === me.id || run.created_by_user_id === me.id)));
  const isAdmin = can("admin");
  const canPrint = can("printers:print");
  const canWriteArchive = canRateArchive(me, archive);
  const note = FETCH_NOTE[archive.fetch_state];

  return (
    <div className="space-y-5 overflow-y-auto pb-6 text-sm">
      {archive.has_thumbnail ? (
        <img src={archiveThumbnailUrl(archive.id)} alt="" className="max-h-48 rounded-lg border border-border" />
      ) : null}
      {archive.has_timelapse ? (
        <TimelapsePlayer
          archiveId={archive.id}
          poster={archive.has_snapshot ? archiveSnapshotUrl(archive.id) : undefined}
          className="aspect-video"
        />
      ) : archive.has_snapshot ? (
        <img
          src={archiveSnapshotUrl(archive.id)}
          alt={t("runDetail.snapshot")}
          className="aspect-video w-full rounded-[6px] border border-border object-cover"
        />
      ) : null}
      {archive.media_note ? <p className="text-muted-foreground">{archive.media_note}</p> : null}
      <div className="flex flex-wrap items-center gap-2 font-mono text-xs text-muted-foreground">
        <Badge variant={archive.result === "completed" ? "default" : "destructive"}>{t(`resultStatus.${archive.result}`, { defaultValue: archive.result })}</Badge>
        <RunCountBadge count={archive.run_count} />
        <span>{printerLabel(archive.printer_name, archive.printer_id == null)}</span>
        {archive.duration_s != null ? <span className="tabular-nums">{humanizeDuration(archive.duration_s)}</span> : null}
        <span>{formatDateTime(archive.finished_at ?? archive.created_at)}</span>
      </div>
      {!canWriteArchive && archive.created_by_username ? (
        <p className="text-muted-foreground">{readOnlyText(t, archive.created_by_username)}</p>
      ) : null}
      {archive.model_id == null && canWriteArchive ? (
        <>
          <Button type="button" variant="outline" size="sm" onClick={() => setLinkOpen(true)}>
            {t("runDetail.linkModel.action")}
          </Button>
          <LinkModelDialog archiveId={archive.id} open={linkOpen} onOpenChange={setLinkOpen} />
        </>
      ) : null}
      <EntityTags target={{ kind: "archive", id: archive.id }} tags={archive.tag_refs} readOnly={!canWriteArchive} />
      {note ? <p className="text-muted-foreground">{t(note)}</p> : null}
      {archive.fetch_error ? <p className="text-destructive">{archive.fetch_error}</p> : null}
      {archive.est_filament && archive.est_filament.length > 0 ? (
        <ul className="space-y-1">
          {archive.est_filament.map((f, i) => (
            <li key={i} className="flex items-center gap-2">
              <FilamentChip color={f.color ?? undefined} material={f.type ?? t("runDetail.filament")} size="sm" />
              {f.grams != null ? <span className="font-mono tabular-nums">{f.grams} g</span> : null}
            </li>
          ))}
        </ul>
      ) : null}
      {(archive.run_count ?? 1) > 1 ? <ArchiveRuns archiveId={archive.id} /> : null}
      {run ? (
        <dl className="space-y-1">
          {run.energy_kwh != null ? (
            <div className="flex justify-between">
              <dt className="text-muted-foreground">{t("runDetail.energyUsed")}</dt>
              <dd className="font-mono tabular-nums">{run.energy_kwh.toFixed(2)} kWh</dd>
            </div>
          ) : null}
          <CostRow label={t("runDetail.filament")} value={run.filament_cost} />
          <CostRow label={t("runDetail.machine")} value={run.machine_cost} />
          <CostRow label={t("runDetail.energy")} value={run.energy_cost} />
          <CostRow label={t("runDetail.wear")} value={run.wear_cost} />
          <CostRow label={t("runDetail.total")} value={run.total_cost} strong />
        </dl>
      ) : null}
      <Rating archive={archive} canRate={canWriteArchive} canEditRun={canEditRun} />
      {can("printers:print") ? (
        <>
          <Button type="button" variant="outline" size="sm" onClick={() => setReprintOpen(true)}>
            {t("runDetail.reprint")}
          </Button>
          <PrintDialog
            open={reprintOpen}
            onOpenChange={setReprintOpen}
            source={{ kind: "archive", archiveId: archive.id }}
          />
        </>
      ) : null}
      <ArchiveEditor
        key={archive.id}
        archive={archive}
        canWrite={canWriteArchive}
        canOverride={canWriteArchive}
        isAdmin={isAdmin}
        onDeleted={onDeleted}
      />
      <PhotoGallery archive={archive} canWrite={canWriteArchive} />
      <SourceFiles archive={archive} canWrite={canWriteArchive} />
      {archive.has_timelapse && canWriteArchive && canPrint ? (
        <>
          <Button type="button" variant="outline" size="sm" onClick={() => setTlOpen(true)}>
            {t("archiveX.timelapse.edit")}
          </Button>
          <TimelapseEditorDialog archive={archive} open={tlOpen} onOpenChange={setTlOpen} />
        </>
      ) : null}
      {archive.has_file ? <ArchiveToolpath archiveId={archive.id} archivePlate={archive.plate} /> : null}
      {archive.has_file ? (
        <Button asChild variant="outline" size="sm">
          <a href={archiveFileUrl(archive.id)} download>
            {t("runDetail.download3mf")}
          </a>
        </Button>
      ) : null}
    </div>
  );
}

export function RunDetailSheet({
  archiveId,
  onOpenChange,
}: {
  archiveId: number | null;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  const { data } = useArchive(archiveId);
  return (
    <Sheet open={archiveId != null} onOpenChange={onOpenChange}>
      <SheetContent className="w-full sm:max-w-md">
        <SheetHeader>
          <SheetTitle>{data ? (data.model_name ?? data.subtask_name ?? t("runDetail.runId", { id: data.id })) : t("runDetail.run")}</SheetTitle>
          <SheetDescription>{t("runDetail.archivedRun")}</SheetDescription>
        </SheetHeader>
        {data ? <Body archive={data} onDeleted={() => onOpenChange(false)} /> : null}
      </SheetContent>
    </Sheet>
  );
}

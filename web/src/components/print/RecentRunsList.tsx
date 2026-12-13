/**
 * The dashboard's cross-printer recent-runs rail widget (P3 Task 8): a
 * compact echo of each archived run -- a result-tone dot, name, printer,
 * grams, and cost -- with inline Good/Reject grading (same `usePatchRun`
 * mutation `RunDetailSheet`'s `Grading` uses) for whoever holds
 * `library:write`. Clicking a row opens the full `RunDetailSheet`.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { usePatchRun } from "@/api/archives";
import { useAuth } from "@/api/auth";
import type { ArchiveOut } from "@/api/types";
import { HistoryIcon } from "lucide-react";
import { EmptyState } from "@/components/ui/empty-state";
import { CompareBar } from "@/components/print/ArchiveCompareDialog";
import { useRunSelection } from "@/components/print/useRunSelection";
import { RunDetailSheet } from "@/components/print/RunDetailSheet";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { StateBadge } from "@/components/ui/state-badge";
import { EMPTY_VALUE, formatCost, formatDateTime } from "@/lib/format";
import { DenseHeader, DenseRow, type DenseColumn } from "@/components/ui/dense-row";
import { runCol } from "@/components/print/runColumns";
import type { TFunction } from "i18next";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { totalGrams } from "@/lib/totalGrams";
import { toneForResult } from "@/lib/printerState";

/** Same widths as print history, hidden by container width so the name stays readable in the rail. */
function recentColumns(t: TFunction, run: ArchiveOut | null): DenseColumn[] {
  const label = (k: string) => t(`printJobHistory.col.${k}`);
  const grams = run ? totalGrams(run) : null;
  return [
    runCol("printer", label("printer"), run?.printer_name || EMPTY_VALUE, { from: "4xl", title: run?.printer_name || undefined }),
    runCol("runs", label("runs"), run ? String(run.run_count ?? 1) : null, { from: "4xl" }),
    runCol("filament", label("filament"), grams != null ? `${grams} g` : EMPTY_VALUE, { from: "md" }),
    runCol("cost", label("cost"), formatCost(run?.run?.total_cost), { from: "md" }),
    runCol("finished", label("finished"), run ? formatDateTime(run.finished_at ?? run.created_at) : null, { from: "xl" }),
  ];
}

const RATING_SLOT = "w-[7.5rem]";

function RunRow({
  run,
  onOpen,
  selected,
  onToggle,
  rateable,
}: {
  rateable: boolean;
  run: ArchiveOut;
  onOpen: (id: number) => void;
  selected: boolean;
  onToggle: () => void;
}) {
  const { t } = useTranslation();
  const patch = usePatchRun();
  const { can } = useAuth();
  const name = run.model_name ?? run.subtask_name ?? t("runDetail.runId", { id: run.id });
  const canGrade = run.run != null && can("library:write");

  return (
    <DenseRow
      selected={selected}
      leading={<Checkbox checked={selected} onCheckedChange={onToggle} aria-label={t("archiveX.compare.select", { name })} />}
      name={
        <button type="button" className="flex max-w-full items-center gap-2 text-left" onClick={() => onOpen(run.id)}>
          <StateBadge tone={toneForResult(run.result)} label="" aria-hidden="true" className="shrink-0" />
          <span className="truncate">{name}</span>
        </button>
      }
      nameTitle={run.printer_name ? `${name} · ${run.printer_name}` : name}
      columns={recentColumns(t, run)}
      trailingWidth={rateable ? RATING_SLOT : undefined}
      trailing={
        canGrade && run.run ? (
          <div className="flex shrink-0 gap-1">
            <Button
              size="sm"
              variant={run.run.quality === "good" ? "secondary" : "outline"}
              className={run.run.quality === "good" ? "border-state-finished text-state-finished" : undefined}
              onClick={() => patch.mutate({ id: run.run!.id, patch: { quality: "good" } })}
            >
              {t("runDetail.good")}
            </Button>
            <Button
              size="sm"
              variant={run.run.quality === "reject" ? "destructive" : "outline"}
              onClick={() => patch.mutate({ id: run.run!.id, patch: { quality: "reject" } })}
            >
              {t("runDetail.reject")}
            </Button>
          </div>
        ) : null
      }
    />
  );
}

export function RecentRunsList({ runs, limit = 10 }: { runs: ArchiveOut[]; limit?: number }) {
  const { t } = useTranslation();
  const [openId, setOpenId] = useState<number | null>(null);
  const shown = runs.slice(0, limit);
  const selection = useRunSelection();
  const { can } = useAuth();
  const rateable = can("library:write");

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("recentRuns.title")}</CardTitle>
        <CompareBar selection={selection} />
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {shown.length === 0 ? (
          <EmptyState icon={HistoryIcon} title={t("dash.empty.runs")} />
        ) : (
          <div className="@container/files">
            <DenseHeader className="hidden @lg/files:flex" leading nameLabel={t("printJobHistory.col.name")} columns={recentColumns(t, null)} trailingWidth={rateable ? RATING_SLOT : undefined} />
            <ul>
            {shown.map((run) => (
              <RunRow
                key={run.id}
                run={run}
                onOpen={setOpenId}
                selected={selection.ids.includes(run.id)}
                onToggle={() => selection.toggle(run.id)}
                rateable={rateable}
              />
            ))}
            </ul>
          </div>
        )}
        <RunDetailSheet archiveId={openId} onOpenChange={(open) => !open && setOpenId(null)} />
      </CardContent>
    </Card>
  );
}

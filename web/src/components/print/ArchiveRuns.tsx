/** An archive's runs (reprints of the same file + plate), newest first. */
import { useTranslation } from "react-i18next";

import { useArchiveRuns } from "@/api/archives";
import { DenseHeader, DenseRow, type DenseColumn } from "@/components/ui/dense-row";
import { Badge } from "@/components/ui/badge";
import type { TFunction } from "i18next";
import type { ArchiveRun } from "@/api/types";
import { EMPTY_VALUE, formatCost, formatDateTime, humanizeDuration, printerLabel } from "@/lib/format";

export function RunCountBadge({ count }: { count: number | undefined }) {
  const { t } = useTranslation();
  if (count == null || count < 2) return null;
  return <Badge variant="secondary">{t("archiveX.runs.count", { count })}</Badge>;
}

function runColumns(t: TFunction, r: ArchiveRun | null): DenseColumn[] {
  const label = (k: string) => t(`archiveX.runs.${k}`);
  const printer = r ? printerLabel(r.printer_name, r.printer_id == null) : "";
  return [
    {
      key: "outcome",
      label: label("outcome"),
      node: r ? (
        <Badge variant={r.outcome === "success" ? "default" : r.outcome === "fail" ? "destructive" : "secondary"}>
          {t(`archiveX.runs.outcomes.${r.outcome}`, { defaultValue: r.outcome })}
        </Badge>
      ) : null,
      from: "always",
      align: "start",
      className: "w-[4.5rem]",
    },
    // Printer and duration are a muted second line in narrow containers (`below`), columns when wide.
    { key: "printer", label: label("printer"), node: printer || EMPTY_VALUE, title: printer || undefined, from: "xl", align: "start", className: "w-28" },
    { key: "duration", label: label("duration"), node: r?.duration_min != null ? humanizeDuration(r.duration_min * 60) : EMPTY_VALUE, from: "xl", className: "w-16" },
    { key: "cost", label: label("cost"), node: formatCost(r?.total_cost), from: "always", className: "w-16" },
  ];
}

export function ArchiveRuns({ archiveId }: { archiveId: number }) {
  const { t } = useTranslation();
  const { data } = useArchiveRuns(archiveId);
  if (!data || data.length === 0) return null;
  return (
    <section className="space-y-2">
      <h3 className="text-sm font-medium">{t("archiveX.runs.title")}</h3>
      <div className="@container/files overflow-hidden rounded-lg border border-border">
        <DenseHeader nameLabel={t("archiveX.runs.date")} columns={runColumns(t, null)} />
        <ul>
          {data.map((r) => (
            <DenseRow
              key={r.id}
              selected={r.is_latest}
              liProps={{ "data-testid": "archive-run", "data-latest": r.is_latest } as React.HTMLAttributes<HTMLLIElement>}
              name={<span className="font-sans text-xs whitespace-nowrap">{formatDateTime(r.finished_at ?? r.printed_at)}</span>}
              meta={r.is_latest ? <Badge variant="outline" className="hidden @xl/files:inline-flex">{t("archiveX.runs.latest")}</Badge> : null}
              columns={runColumns(t, r)}
              below={
                r.is_latest || r.printer_name || r.duration_min != null ? (
                  <div className="px-2 pb-1.5 text-xs text-muted-foreground @xl/files:hidden">
                    {[r.is_latest ? t("archiveX.runs.latest") : null, printerLabel(r.printer_name, r.printer_id == null), r.duration_min != null ? humanizeDuration(r.duration_min * 60) : null].filter(Boolean).join(" · ")}
                  </div>
                ) : undefined
              }
            />
          ))}
        </ul>
      </div>
    </section>
  );
}

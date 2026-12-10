/** An archive's runs (reprints of the same file + plate), newest first. */
import { useTranslation } from "react-i18next";

import { useArchiveRuns } from "@/api/archives";
import { DenseRow } from "@/components/ui/dense-row";
import { Badge } from "@/components/ui/badge";
import { formatCost, formatDateTime, humanizeDuration } from "@/lib/format";

export function RunCountBadge({ count }: { count: number | undefined }) {
  const { t } = useTranslation();
  if (count == null || count < 2) return null;
  return <Badge variant="secondary">{t("archiveX.runs.count", { count })}</Badge>;
}

export function ArchiveRuns({ archiveId }: { archiveId: number }) {
  const { t } = useTranslation();
  const { data } = useArchiveRuns(archiveId);
  if (!data || data.length === 0) return null;
  return (
    <section className="space-y-2">
      <h3 className="text-sm font-medium">{t("archiveX.runs.title")}</h3>
      <ul className="@container/files rounded-lg border border-border">
        {data.map((r) => (
          <DenseRow
            key={r.id}
            selected={r.is_latest}
            liProps={{ "data-testid": "archive-run", "data-latest": r.is_latest } as React.HTMLAttributes<HTMLLIElement>}
            name={formatDateTime(r.finished_at ?? r.printed_at)}
            meta={
              <>
                {r.is_latest ? <Badge variant="outline">{t("archiveX.runs.latest")}</Badge> : null}
                <Badge variant={r.outcome === "success" ? "default" : "destructive"}>{r.outcome}</Badge>
                <span className="truncate">{r.printer_name ?? "--"}</span>
              </>
            }
            columns={[
              { key: "cost", node: formatCost(r.total_cost), from: "sm", className: "w-16 font-mono" },
              { key: "duration", node: r.duration_min != null ? humanizeDuration(r.duration_min * 60) : "--", from: "sm", className: "w-16 font-mono" },
            ]}
          />
        ))}
      </ul>
    </section>
  );
}

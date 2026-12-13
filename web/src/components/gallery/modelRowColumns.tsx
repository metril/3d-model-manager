import type { TFunction } from "i18next";

import type { ModelSummary } from "@/api/types";
import type { DenseColumn } from "@/components/ui/dense-row";
import { EMPTY_VALUE, formatDate, humanizeDuration } from "@/lib/format";

/** Columns shared by rows and the list header (`model` null = header). */
export function modelRowColumns(t: TFunction, model: ModelSummary | null): DenseColumn[] {
  return [
    {
      key: "files",
      label: t("library.col.files"),
      node: model ? <span data-testid="model-row-meta">{t("modelCard.files", { count: model.file_count })}</span> : null,
      from: "sm",
      className: "w-16",
    },
    { key: "time", label: t("library.col.time"), node: model ? (model.print_time_s !== null ? humanizeDuration(model.print_time_s) : EMPTY_VALUE) : null, from: "lg", className: "w-20" },
    {
      key: "updated",
      label: t("library.col.updated"),
      node: model ? <span title={t("modelCard.updated", { date: formatDate(model.updated_at) })}>{formatDate(model.updated_at)}</span> : null,
      from: "md",
      className: "w-24",
    },
  ];
}

/** Slots the row reserves; the list header passes the same ones. */
export const MODEL_ROW_SLOTS = { hoverWidth: "w-20", kebab: true } as const;

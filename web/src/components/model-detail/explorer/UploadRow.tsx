import { AlertTriangleIcon, Loader2Icon, RotateCcwIcon, XIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { DenseRow } from "@/components/ui/dense-row";
import { EXPLORER_SLOTS, explorerColumns } from "./rowLayout";
import { Progress } from "@/components/ui/progress";
import { EMPTY_VALUE, humanizeBytes } from "@/lib/format";
import type { QueueItem } from "@/components/upload/UploadQueueItem";

/** One inline pending-upload row at the top of the file list: spinner thumb, name, progress and
 * the per-item cancel / retry / dismiss (and "Upload anyway" for a duplicate) controls. */
export function UploadRow({
  item,
  onCancel,
  onRetry,
  onRemove,
  onUploadAnyway,
}: {
  item: QueueItem;
  onCancel: () => void;
  onRetry: () => void;
  onRemove: () => void;
  onUploadAnyway: () => void;
}) {
  const { t } = useTranslation();
  const busy = item.status === "pending" || item.status === "uploading" || item.status === "processing";
  const problem = item.status === "failed" || item.status === "duplicate";
  const status =
    item.status === "duplicate" && item.duplicate
      ? t("explorer.upload.duplicateOf", { name: item.duplicate.existing.name })
      : item.status === "failed"
        ? (item.error ?? t("upload.status.failed"))
        : t(`upload.status.${item.status}`);
  return (
    <DenseRow
      liProps={{ "aria-label": t("explorer.upload.row", { path: item.relPath }) }}
      expander={null}
      leading={null}
      thumb={
        <div className="flex size-8 items-center justify-center rounded bg-muted">
          {problem ? <AlertTriangleIcon className="size-4 text-destructive" /> : <Loader2Icon className="size-4 animate-spin text-primary" />}
        </div>
      }
      name={item.relPath}
      nameTitle={item.relPath}
      meta={
        <>
          {item.status === "uploading" || item.status === "processing" ? (
            <Progress value={item.progress} aria-label={t("explorer.upload.progress", { path: item.relPath })} className="h-1 w-28 shrink-0" />
          ) : null}
          <span className={problem ? "truncate text-destructive" : "truncate"}>{status}</span>
        </>
      }
      columns={explorerColumns(humanizeBytes(item.size), EMPTY_VALUE)}
      {...EXPLORER_SLOTS}
      trailing={
        <>
          {item.status === "duplicate" ? (
            <Button type="button" size="sm" variant="outline" onClick={onUploadAnyway}>
              {t("explorer.upload.anyway")}
            </Button>
          ) : null}
          {item.status === "failed" ? (
            <Button type="button" size="icon-sm" variant="ghost" aria-label={t("explorer.upload.retry", { path: item.relPath })} onClick={onRetry}>
              <RotateCcwIcon className="size-4" />
            </Button>
          ) : null}
        </>
      }
      kebab={
        <Button
          type="button"
          size="icon-sm"
          variant="ghost"
          aria-label={t(busy && item.status === "uploading" ? "explorer.upload.cancel" : "explorer.upload.dismiss", { path: item.relPath })}
          disabled={item.status === "processing" || item.status === "pending"}
          onClick={item.status === "uploading" ? onCancel : onRemove}
        >
          <XIcon className="size-4" />
        </Button>
      }
    />
  );
}

/**
 * Expanded queue-row detail: what the slice produced (time, grams, per-plate
 * breakdown), the last error with a "View log" dialog when the sidecar
 * returned output, and Cancel while the entry is slicing.
 */
import { useState } from "react";

import { useAuth } from "@/api/auth";
import { useCancelQueueSlice } from "@/api/queue";
import { isOwnerOrAdmin } from "@/lib/permissions";
import type { QueueEntry } from "@/api/types";
import { SliceLogDialog } from "@/components/slice/SliceLogDialog";
import { Button } from "@/components/ui/button";
import { describeOverrides, overrideCount } from "@/components/print/printSettings";
import { humanizeDuration } from "@/lib/format";
import { useTranslation } from "react-i18next";

export function QueueEntryDetail({ entry }: { entry: QueueEntry }) {
  const { t } = useTranslation();
  const cancel = useCancelQueueSlice();
  const [logOpen, setLogOpen] = useState(false);
  const meta = entry.sliced_meta;
  const slicing = entry.state === "slicing";
  const { can, data: me } = useAuth();
  const canManage = can("printers:print") && isOwnerOrAdmin(me, entry.created_by?.id);
  const opts = entry.slice_options;
  const mismatchKeys = entry.override_mismatch ?? [];
  const nOv = opts?.overrides ? overrideCount(opts.overrides) : 0;
  const overrideList = opts?.overrides ? describeOverrides(opts.overrides) : [];

  return (
    <div className="mt-2 space-y-2 rounded-md bg-muted/50 p-3 text-xs" data-testid="queue-entry-detail">
      {meta ? (
        <div className="space-y-1">
          <p className="font-medium">
            {meta.file_name ?? t("queueDetail.slicedFile")}
            <span className="font-normal text-muted-foreground">
              {meta.print_time_s != null ? ` · ${humanizeDuration(meta.print_time_s)}` : ""}
              {meta.filament_g != null ? ` · ${Math.round(meta.filament_g)} g` : ""}
              {meta.plate_count ? ` · ${t("queueDetail.plates", { count: meta.plate_count })}` : ""}
            </span>
          </p>
          {meta.plates.length > 1 ? (
            <ul className="text-muted-foreground">
              {meta.plates.map((p) => (
                <li key={p.index}>
                  {t("queuePage.plate", { plate: p.index })}
                  {p.prediction_s != null ? ` · ${humanizeDuration(p.prediction_s)}` : ""}
                  {p.weight_g != null ? ` · ${Math.round(p.weight_g)} g` : ""}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : (
        <p className="text-muted-foreground">
          {entry.sliced_file_id != null ? t("queueDetail.extracting") : t("queueDetail.notSliced")}
        </p>
      )}
      {opts?.base ? (
        <div className="space-y-1" data-testid="queue-settings">
          <p className="font-medium">
            {opts.base === "recipe"
              ? t("queueDetail.settingsRecipe", { name: entry.recipe_name ?? t("printDialog.recipe") })
              : t("queueDetail.settingsFile", { overrides: t("printSettings.overrideCount", { count: nOv }) })}
          </p>
          {overrideList.length > 0 ? (
            <ul className="text-muted-foreground">
              {overrideList.map((o) => (
                <li key={o}>{o}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {mismatchKeys.length > 0 ? (
        <p role="alert" className="font-medium text-warning" data-testid="queue-override-mismatch">
          {t("queueDetail.mismatch", { keys: mismatchKeys.join(", ") })}
        </p>
      ) : null}
      {entry.last_error ? (
        <p className="text-destructive">
          {entry.last_error}
          {(entry.attempts ?? 0) > 0 ? ` (${t("queuePage.attempts", { n: entry.attempts })})` : ""}
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2">
        {entry.last_log ? (
          <Button type="button" size="sm" variant="outline" onClick={() => setLogOpen(true)}>
            {t("queueDetail.viewLog")}
          </Button>
        ) : null}
        {slicing && canManage ? (
          <Button type="button" size="sm" variant="outline" disabled={cancel.isPending} onClick={() => cancel.mutate(entry.id)}>
            {t("queueDetail.cancelSlicing")}
          </Button>
        ) : null}
      </div>
      <SliceLogDialog open={logOpen} onOpenChange={setLogOpen} error={entry.last_error} log={entry.last_log} />
    </div>
  );
}

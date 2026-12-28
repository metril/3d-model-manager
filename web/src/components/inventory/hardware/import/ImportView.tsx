/** One import: being read, to tick, being added, and how it ended. */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { RUNNING, useApplyImport, useImport, useImportAction } from "@/api/hardwareImports";
import type { HardwareImport } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DialogFooter } from "@/components/ui/dialog";
import { Progress } from "@/components/ui/progress";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { failure } from "@/lib/hardware";
import { Columns } from "./Columns";
import { PackHead } from "./PackHead";
import type { Review } from "./review";
import { ReviewList } from "./ReviewList";
import { applyBody, pickedCount } from "./selection";

interface Props {
  id: number;
  review: Review;
  onReview: (update: (r: Review) => Review) => void;
  onBack: () => void;
  onClose: () => void;
}

export function ImportView({ id, review, onReview, onBack, onClose }: Props) {
  const { t } = useTranslation();
  const query = useImport(id);
  const row = query.data;
  if (!row)
    return (
      <>
        <p role={query.isError ? "alert" : undefined} className="flex-1 text-muted-foreground">
          {query.isError ? failure(query.error, t("hardwareImport.loadFailed")) : t("hardwareImport.loading")}
        </p>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onBack}>{t("hardwareImport.back")}</Button>
        </DialogFooter>
      </>
    );
  return <Loaded row={row} review={review} onReview={onReview} onBack={onBack} onClose={onClose} />;
}

function Loaded({ row, review, onReview, onBack, onClose }: Omit<Props, "id"> & { row: HardwareImport }) {
  const { t } = useTranslation();
  const apply = useApplyImport(row.id);
  const act = useImportAction(row.id);
  const [tab, setTab] = useState("parts");
  const fail = (error: unknown) => toast.error(failure(error, t("hardwarePage.saveFailed")));
  const running = RUNNING.has(row.state);
  const listing = row.columns !== null && (row.state === "ready" || (review.open && !running));
  const unknown = Object.entries(row.columns ?? {}).filter(([, v]) => !v).map(([k]) => k);
  const count = pickedCount(review.selection, row.counts);
  const hasStock = Object.values(row.columns ?? {}).includes("quantity");
  const canMap = row.state === "ready" || row.state === "failed";
  const resumable = row.state === "cancelled" || row.state === "failed";
  const undoable = (row.state === "done" || resumable) && row.picked > 0 && row.done > 0;

  return (
    <>
      <PackHead row={row} />
      {row.notes.length > 0 && (
        <ul className="max-h-16 shrink-0 overflow-y-auto text-xs text-muted-foreground">
          {row.notes.map((note, i) => (
            <li key={i}>{note}</li>
          ))}
        </ul>
      )}
      {listing ? (
        <>
          <Tabs value={tab} onValueChange={setTab}>
            <TabsList aria-label={t("hardwareImport.title")}>
              <TabsTrigger value="parts">{t("hardwareImport.parts")}</TabsTrigger>
              <TabsTrigger value="columns" disabled={!canMap} title={canMap ? undefined : t("hardwareImport.columnsDone")}>
                {t("hardwareImport.columns")}
              </TabsTrigger>
            </TabsList>
          </Tabs>
          {tab === "columns" && canMap ? (
            <Columns key={JSON.stringify(row.columns)} row={row} />
          ) : (
            <>
              {unknown.length > 0 && (
                <p className="text-sm break-words">
                  {t("hardwareImport.unknownColumns", { count: unknown.length, names: unknown.join(", ") })}{" "}
                  {canMap && (
                    <button type="button" className="underline underline-offset-2" onClick={() => setTab("columns")}>
                      {t("hardwareImport.match")}
                    </button>
                  )}
                </p>
              )}
              <ReviewList
                row={row}
                selection={review.selection}
                onSelect={(update) => onReview((r) => ({ ...r, selection: update(r.selection) }))}
                status={review.status}
                onStatus={(status) => onReview((r) => ({ ...r, status }))}
              />
            </>
          )}
        </>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto">
          <p role="status" className="font-medium">{t(`hardwareImport.state.${row.state}`)}</p>
          {running ? (
            <>
              <Progress aria-label={t(`hardwareImport.state.${row.state}`)} value={row.total ? (row.done / row.total) * 100 : 0} />
              <p className="tabular-nums">
                {row.total ? t("hardwareImport.progress", { done: row.done, total: row.total }) : t("hardwareImport.read", { count: row.done })}
              </p>
              <p className="text-sm text-muted-foreground">{t("hardwareImport.carriesOn")}</p>
            </>
          ) : (
            <>
              {row.error && <p role="alert" className="break-words text-destructive">{row.error}</p>}
              {row.state !== "undone" && row.picked > 0 && (
                <p>{t("hardwareImport.progress", { done: row.done, total: row.picked })}</p>
              )}
              {row.counts.refused > 0 && row.columns !== null && (
                <p>
                  {t("hardwareImport.refusedRows", { count: row.counts.refused })}{" "}
                  <button
                    type="button"
                    className="underline underline-offset-2"
                    onClick={() => onReview((r) => ({ ...r, open: true, status: "refused" }))}
                  >
                    {t("hardwareImport.showThem")}
                  </button>
                </p>
              )}
            </>
          )}
        </div>
      )}
      <DialogFooter className="items-center">
        <Button type="button" variant="outline" className="sm:mr-auto" onClick={onBack}>{t("hardwareImport.back")}</Button>
        {listing && tab === "parts" && hasStock && (
          <label className="flex items-center gap-2">
            {t("hardwareImport.stock")}
            <Checkbox checked={review.stock} onCheckedChange={(v) => onReview((r) => ({ ...r, stock: v === true }))} />
          </label>
        )}
        {running && (
          <Button type="button" variant="outline" disabled={act.isPending} onClick={() => act.mutate("cancel", { onError: fail })}>
            {t("hardwareImport.stop")}
          </Button>
        )}
        {!listing && undoable && (
          <Button type="button" variant="outline" disabled={act.isPending} onClick={() => act.mutate("undo", { onError: fail })}>
            {t("hardwareImport.undo")}
          </Button>
        )}
        {!listing && resumable && (
          <Button type="button" disabled={act.isPending} onClick={() => act.mutate("resume", { onError: fail })}>
            {t(row.state === "failed" ? "hardwareImport.retry" : "hardwareImport.goOn")}
          </Button>
        )}
        {!listing && !running && row.columns !== null && (
          <Button type="button" variant="outline" onClick={() => onReview((r) => ({ ...r, open: true, status: undefined }))}>
            {t("hardwareImport.showList")}
          </Button>
        )}
        {!listing && row.state === "done" && (
          <Button type="button" onClick={onClose}>{t("common.close")}</Button>
        )}
        {listing && tab === "parts" && (
          <Button
            type="button"
            className="sm:min-w-32"
            disabled={count <= 0 || apply.isPending}
            title={count <= 0 ? t("hardwareImport.nothingTicked") : undefined}
            onClick={() =>
              apply.mutate(
                { ...applyBody(review.selection), ...(review.stock && { stock: true }) },
                { onSuccess: () => onReview((r) => ({ ...r, open: false })), onError: fail },
              )
            }
          >
            {t("hardwareImport.importN", { count })}
          </Button>
        )}
      </DialogFooter>
    </>
  );
}

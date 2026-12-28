/** One import: being read, to tick, being added, and how it ended. */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { RUNNING, useApplyImport, useImport, useImportAction, useImportChanges } from "@/api/hardwareImports";
import { ApiError } from "@/api/client";
import type { HardwareImport } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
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
import { applyBody } from "./selection";
import { useStepFocus } from "./stepFocus";
import { UndoReport } from "./UndoReport";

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
  // Forgotten in another window: what was read of it is gone too.
  const gone = query.error instanceof ApiError && query.error.status === 404;
  const row = gone ? undefined : query.data;
  if (!row)
    return (
      <>
        <p role={query.isError ? "alert" : undefined} className="flex-1 text-muted-foreground">
          {gone ? t("hardwareImport.forgotten") : query.isError ? failure(query.error, t("hardwareImport.loadFailed")) : t("hardwareImport.loading")}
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
  const { data: me } = useAuth();
  const [tab, setTab] = useState("parts");
  const [confirmed, setConfirmed] = useState(false);
  const fail = (error: unknown) => toast.error(failure(error, t("hardwarePage.saveFailed")));
  const running = RUNNING.has(row.state);
  // Where an undo is stopped there is nothing to tick: it goes on first.
  const unfinishedUndo = row.phase === "undoing" && !running;
  const listing = row.columns !== null && !unfinishedUndo && (row.state === "ready" || (review.open && !running));
  const unknown = Object.entries(row.columns ?? {}).filter(([, v]) => !v).map(([k]) => k);
  const stockOnly = row.stock_only ?? 0;
  const body = applyBody(review.selection);
  const count = useImportChanges(row, body, listing && row.state !== "undone").data?.changes;
  const guesses = Object.keys(row.guessed ?? {});
  const unconfirmed = guesses.length > 0 && !confirmed;
  const hasStock = Object.values(row.columns ?? {}).includes("quantity");
  // A row already added keeps the reading it was added with.
  const canMap = (row.state === "ready" || row.state === "failed") && !row.applied;
  const mapping = listing && tab === "columns" && canMap;
  const resumable = row.state === "cancelled" || row.state === "failed";
  const undoable = (row.state === "done" || resumable) && !unfinishedUndo && row.applied > 0;

  const head = useStepFocus<HTMLDivElement>(listing ? (mapping ? "columns" : "list") : row.state);

  return (
    <>
      <PackHead ref={head} row={row} />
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
          {mapping ? (
            <Columns key={JSON.stringify(row.columns)} row={row} onBack={onBack} />
          ) : (
            // On a low screen this part scrolls, so that the list keeps its height.
            <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto">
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
              {guesses.length > 0 && (
                <p className="text-sm break-words">
                  {t("hardwareImport.guessed", {
                    what: guesses.map((h) => `${h} = ${t(`hardwareImport.field.${row.guessed![h]}`, { defaultValue: row.guessed![h] })}`).join(", "),
                  })}{" "}
                  <label className="inline-flex items-center gap-2 align-middle whitespace-nowrap">
                    {t("hardwareImport.guessRight")}
                    <Checkbox checked={confirmed} onCheckedChange={(v) => setConfirmed(v === true)} />
                  </label>
                </p>
              )}
              <ReviewList
                row={row}
                selection={review.selection}
                onSelect={(update) => onReview((r) => ({ ...r, selection: update(r.selection) }))}
                status={review.status}
                onStatus={(status) => onReview((r) => ({ ...r, status }))}
              />
            </div>
          )}
        </>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto">
          <p role="status" className="font-medium">{t(`hardwareImport.state.${row.state}`)}</p>
          {running ? (
            <>
              <Progress aria-label={t(`hardwareImport.state.${row.state}`)} value={row.total ? (row.done / row.total) * 100 : 0} />
              <p className="tabular-nums">
                {row.total ? t("hardwareImport.progress", { done: row.done, count: row.total }) : t("hardwareImport.read", { count: row.done })}
              </p>
              <p className="text-sm text-muted-foreground">{t("hardwareImport.carriesOn")}</p>
            </>
          ) : (
            <>
              {row.error && <p role="alert" className="break-words text-destructive">{row.error}</p>}
              {unfinishedUndo ? (
                <p>{t("hardwareImport.progress", { done: row.done, count: row.total ?? 0 })}</p>
              ) : (
                row.state !== "undone" &&
                row.picked > 0 && <p>{t("hardwareImport.progress", { done: row.done, count: row.picked })}</p>
              )}
              {row.undo && <UndoReport id={row.id} undo={row.undo} />}
              {row.counts.refused > 0 && row.columns !== null && !unfinishedUndo && (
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
      {/* Back first and the main one last: on a phone the main one is on top. */}
      {!mapping && (
        <DialogFooter className="sm:items-center">
          <Button type="button" variant="outline" className="sm:mr-auto" onClick={onBack}>{t("hardwareImport.back")}</Button>
          {listing && (hasStock || stockOnly > 0) && (
            <label className="flex items-center justify-center gap-2">
              {t("hardwareImport.stock", { name: me?.username ?? "" })}
              <Checkbox
                checked={review.selection.stock}
                onCheckedChange={(v) => onReview((r) => ({ ...r, selection: { ...r.selection, stock: v === true } }))}
              />
            </label>
          )}
          {running && (
            <Button type="button" variant="outline" disabled={act.isPending} onClick={() => act.mutate("cancel", { onError: fail })}>
              {t("hardwareImport.stop")}
            </Button>
          )}
          {!listing && !running && !unfinishedUndo && row.columns !== null && (
            <Button type="button" variant="outline" onClick={() => onReview((r) => ({ ...r, open: true, status: undefined }))}>
              {t("hardwareImport.showList")}
            </Button>
          )}
          {!listing && undoable && (
            <ConfirmDialog
              trigger={
                <Button type="button" variant="outline" disabled={act.isPending}>
                  {t("hardwareImport.undo")}
                </Button>
              }
              title={t("hardwareImport.undoTitle")}
              description={
                row.undoable_parts
                  ? t("hardwareImport.undoParts", { count: row.undoable_parts })
                  : t("hardwareImport.undoOther")
              }
              confirmLabel={t("hardwareImport.undo")}
              destructive
              onConfirm={() => act.mutate("undo", { onError: fail })}
            />
          )}
          {!listing && resumable && (
            <Button type="button" disabled={act.isPending} onClick={() => act.mutate("resume", { onError: fail })}>
              {t(row.state === "failed" ? "hardwareImport.retry" : unfinishedUndo ? "hardwareImport.goOnUndo" : "hardwareImport.goOn")}
            </Button>
          )}
          {!listing && row.state === "done" && (
            <Button type="button" onClick={onClose}>{t("common.close")}</Button>
          )}
          {listing && (
            <Button
              type="button"
              className="sm:min-w-32"
              disabled={!count || unconfirmed || apply.isPending}
              title={unconfirmed ? t("hardwareImport.confirmFirst") : count === 0 ? t("hardwareImport.nothingTicked") : undefined}
              onClick={() =>
                apply.mutate(
                  { ...body, ...(guesses.length > 0 && { confirm_guesses: true }) },
                  { onSuccess: () => onReview((r) => ({ ...r, open: false })), onError: fail },
                )
              }
            >
              {count === undefined ? t("hardwareImport.button") : t("hardwareImport.importN", { count })}
            </Button>
          )}
        </DialogFooter>
      )}
    </>
  );
}

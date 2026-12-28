/** Import hardware: choose a source, tick what to take, follow it. What the
 * server holds survives closing; what is ticked lives as long as the dialog's owner. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useImport } from "@/api/hardwareImports";
import type { HardwareImport } from "@/api/types";

import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ImportView } from "./ImportView";
import { keptSome, newReview, type Review } from "./review";
import { SourceStep } from "./SourceStep";

/** What has happened to the catalogue so far. */
function promise(row: HardwareImport | undefined) {
  if (!row || row.state === "ready" || row.state === "reading") return "hardwareImport.desc";
  if (row.phase === "undoing" && row.state !== "undoing") return "hardwareImport.about.undoStopped";
  if (row.state === "undone" && keptSome(row.undo)) return "hardwareImport.about.undoneKept";
  if ((row.state === "cancelled" || row.state === "failed") && !row.applied) return "hardwareImport.about.nothing";
  return `hardwareImport.about.${row.state}`;
}

export function ImportDialog({
  open,
  onClose,
  start,
  afterClose,
}: {
  open: boolean;
  onClose: () => void;
  start?: number | null;
  /** In place of giving the focus back to what opened it. */
  afterClose?: () => void;
}) {
  const { t } = useTranslation();
  const [id, setId] = useState<number | null>(start ?? null);
  const [reviews, setReviews] = useState<Record<number, Review>>({});
  const [wasOpen, setWasOpen] = useState(open);
  const shown = useImport(open ? id : null).data;
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open && start !== undefined) setId(start);
  }
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        className="flex h-[min(48rem,calc(100dvh-2rem))] flex-col gap-3 sm:max-w-4xl"
        onCloseAutoFocus={(e) => {
          if (!afterClose) return;
          e.preventDefault();
          afterClose();
        }}
        // A click beside it would lose the place.
        onPointerDownOutside={(e) => e.preventDefault()}
      >
        <DialogHeader>
          <DialogTitle>{t("hardwareImport.title")}</DialogTitle>
          <DialogDescription>{t(promise(id === null ? undefined : shown))}</DialogDescription>
        </DialogHeader>
        {id === null ? (
          <SourceStep onOpen={setId} onClose={onClose} />
        ) : (
          <ImportView
            key={id}
            id={id}
            review={reviews[id] ?? newReview()}
            onReview={(update) => setReviews((all) => ({ ...all, [id]: update(all[id] ?? newReview()) }))}
            // The list was a look: opened again, it says where it stands.
            onBack={() => {
              setReviews((all) => (all[id] ? { ...all, [id]: { ...all[id], open: false } } : all));
              setId(null);
            }}
            onClose={onClose}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

/** Import hardware: choose a source, tick what to take, follow it. What the
 * server holds survives closing; what is ticked lives as long as the dialog's owner. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ImportView } from "./ImportView";
import { newReview, type Review } from "./review";
import { SourceStep } from "./SourceStep";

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
          <DialogDescription>{t("hardwareImport.desc")}</DialogDescription>
        </DialogHeader>
        {id === null ? (
          <SourceStep onOpen={setId} onClose={onClose} />
        ) : (
          <ImportView
            key={id}
            id={id}
            review={reviews[id] ?? newReview()}
            onReview={(update) => setReviews((all) => ({ ...all, [id]: update(all[id] ?? newReview()) }))}
            onBack={() => setId(null)}
            onClose={onClose}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

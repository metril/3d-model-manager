import { useState } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useCreateRevision } from "@/api/library";
import type { ModelDetail } from "@/api/types";
import { Button } from "@/components/ui/button";
import { DialogClose, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

export function NewRevisionDialog({
  model,
  open,
  onOpenChange,
}: {
  model: ModelDetail;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState("");
  const [note, setNote] = useState("");
  const createRevision = useCreateRevision(model.slug, model.id);

  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    createRevision.mutate(
      { name: name || undefined, note: note || undefined },
      {
        onSuccess: () => {
          onOpenChange(false);
          setName("");
          setNote("");
        },
      },
    );
  }

  function handleOpenChange(next: boolean) {
    onOpenChange(next);
    if (!next) {
      setName("");
      setNote("");
      createRevision.reset();
    }
  }

  const errorMessage =
    createRevision.error instanceof ApiError
      ? createRevision.error.detail
      : createRevision.error
        ? t("mdRevisions.couldNotCreate")
        : null;

  return (
      <FormDialog
        open={open}
        onOpenChange={handleOpenChange}
        dirty={name !== "" || note !== ""}
        busy={createRevision.isPending}
      >
        <form onSubmit={handleSubmit}>
          <DialogHeader>
            <DialogTitle>{t("mdRevisions.newRevision")}</DialogTitle>
            <DialogDescription>
              {t("mdRevisions.newDesc")}
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-3 py-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="revision-name">{t("mdRevisions.name")}</Label>
              <Input id="revision-name" value={name} onChange={(event) => setName(event.target.value)} autoFocus />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="revision-note">{t("mdRevisions.note")}</Label>
              <Textarea id="revision-note" value={note} onChange={(event) => setNote(event.target.value)} rows={3} />
            </div>
            {errorMessage ? (
              <p role="alert" className="text-sm text-destructive">
                {errorMessage}
              </p>
            ) : null}
          </div>
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline">
                {t("common.cancel")}
              </Button>
            </DialogClose>
            <Button type="submit" disabled={createRevision.isPending}>
              {createRevision.isPending ? t("mdRevisions.creating") : t("mdRevisions.create")}
            </Button>
          </DialogFooter>
        </form>
      </FormDialog>
  );
}

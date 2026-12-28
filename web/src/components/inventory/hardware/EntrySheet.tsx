/** A catalogue entry and its makers. */
import { cn } from "@/lib/utils";
import { ROW_LINE } from "@/components/ui/row-line";
import { useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { useDeleteHardware, useDeleteSource } from "@/api/hardware";
import type { HardwareOut, HardwareSource } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { NewHardwareDialog } from "@/components/guide-editor/NewHardwareDialog";
import { SourceDialog } from "@/components/inventory/hardware/SourceDialog";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { failure, makerName } from "@/lib/hardware";

type Open = { kind: "source"; source: HardwareSource | null } | { kind: "entry" } | null;

export function EntrySheet({
  hardware,
  onClose,
  opener,
}: {
  hardware: HardwareOut | null;
  onClose: () => void;
  /** What opened it, to give the focus back to. */
  opener: RefObject<HTMLElement | null>;
}) {
  const { t } = useTranslation();
  const { can, data: user } = useAuth();
  const isAdmin = can("admin");
  const [open, setOpen] = useState<Open>(null);
  const [removing, setRemoving] = useState<HardwareSource | "entry" | null>(null);
  const deleteSource = useDeleteSource(hardware?.id ?? 0);
  const deleteEntry = useDeleteHardware();
  const refused = (error: unknown) => toast.error(failure(error, t("hardwarePage.saveFailed")));

  return (
    <>
      {/* Forms sit below a sheet, so it steps aside while one is open. */}
      <Sheet open={hardware !== null && !open} onOpenChange={(next) => !next && onClose()}>
        <SheetContent
          side="right"
          className="sm:max-w-lg"
          onCloseAutoFocus={(event) => {
            // Not while only stepping aside for a form.
            if (hardware !== null || !opener.current?.isConnected) return;
            event.preventDefault();
            opener.current.focus();
          }}
        >
          {hardware && (
            <>
              <SheetHeader>
                <SheetTitle className="break-words">{hardware.name}</SheetTitle>
                <SheetDescription>{hardware.standard ?? t(`guideEditor.option.${hardware.category}`)}</SheetDescription>
              </SheetHeader>
              <div className="flex flex-col gap-4 overflow-y-auto px-4 pb-4">
                {hardware.notes && <p className="break-words">{hardware.notes}</p>}
                <section aria-label={t("hardwarePage.makers")}>
                  <div className="flex items-center justify-between gap-2 pb-2">
                    <h3 className="font-semibold">{t("hardwarePage.makers")}</h3>
                    {can("inventory:write") && (
                      <Button type="button" variant="outline" size="sm" onClick={() => setOpen({ kind: "source", source: null })}>
                        {t("hardwarePage.addMaker")}
                      </Button>
                    )}
                  </div>
                  {hardware.sources.length === 0 ? (
                    <p className="text-muted-foreground">{t("hardwarePage.noMakers")}</p>
                  ) : (
                    <ul className="border-y border-border">
                      {hardware.sources.map((s) => {
                        const name = makerName(t, s);
                        const own = can("inventory:write") && (isAdmin || s.created_by_user_id === user?.id);
                        return (
                          <li key={s.id} className={cn(ROW_LINE, "flex items-center gap-2 py-2")}>
                            <div className="min-w-0 flex-1 break-words">
                              {s.url ? (
                                <a href={s.url} target="_blank" rel="noreferrer" className="underline underline-offset-4">
                                  {name}
                                </a>
                              ) : (
                                name
                              )}
                              <span className="block text-xs text-muted-foreground">
                                {[s.hole_mm != null && t("hardwarePage.hole", { mm: s.hole_mm }), s.notes].filter(Boolean).join(" · ")}
                              </span>
                            </div>
                            {own && (
                              <>
                                <Button type="button" variant="ghost" size="sm" aria-label={t("hardwarePage.editNamed", { name })} onClick={() => setOpen({ kind: "source", source: s })}>
                                  {t("common.edit")}
                                </Button>
                                <Button type="button" variant="ghost" size="sm" aria-label={t("hardwarePage.removeNamed", { name })} onClick={() => setRemoving(s)}>
                                  {t("common.remove")}
                                </Button>
                              </>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </section>
                {isAdmin && (
                  <div className="flex gap-2">
                    <Button type="button" variant="outline" className="flex-1" onClick={() => setOpen({ kind: "entry" })}>
                      {t("hardwarePage.editEntry")}
                    </Button>
                    <Button type="button" variant="destructive" className="flex-1" onClick={() => setRemoving("entry")}>
                      {t("hardwarePage.deleteEntry")}
                    </Button>
                  </div>
                )}
              </div>
            </>
          )}
        </SheetContent>
      </Sheet>
      {hardware && open?.kind === "source" && <SourceDialog hardwareId={hardware.id} source={open.source} onClose={() => setOpen(null)} />}
      {hardware && open?.kind === "entry" && <NewHardwareDialog editing={hardware} onClose={() => setOpen(null)} />}
      {hardware && removing && (
        <ConfirmDialog
          open
          onOpenChange={(next) => !next && setRemoving(null)}
          title={t("hardwarePage.removeTitle", { name: removing === "entry" ? hardware.name : makerName(t, removing) })}
          description={t("hardwarePage.inUseRefused")}
          confirmLabel={t("common.remove")}
          cancelLabel={t("common.cancel")}
          destructive
          onConfirm={() =>
            removing === "entry"
              ? deleteEntry.mutate(hardware.id, { onSuccess: onClose, onError: refused })
              : deleteSource.mutate(removing.id, { onError: refused })
          }
        />
      )}
    </>
  );
}

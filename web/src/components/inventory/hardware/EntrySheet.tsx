/** A catalogue entry, its makers and its files. */
import { lazy, Suspense, useRef, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { useDeleteHardware, useDeleteSource, useHardwareEntry } from "@/api/hardware";
import type { HardwareSource } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { NewHardwareDialog } from "@/components/guide-editor/NewHardwareDialog";
import { SourceDialog } from "@/components/inventory/hardware/SourceDialog";
import { Button } from "@/components/ui/button";
import { ROW_LINE } from "@/components/ui/row-line";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { failure, makerName } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { HardwareFiles } from "./HardwareFiles";
import { ExportDialog } from "./import/ExportDialog";
import { useUploads } from "./uploads";

// three.js stays out of the page until a file is looked at.
const CadDialog = lazy(() => import("./CadDialog").then((m) => ({ default: m.CadDialog })));

type Open = { kind: "source"; source: HardwareSource | null } | { kind: "entry" } | { kind: "cad"; sourceId: number | null } | { kind: "export" } | null;

const nameOf = (el: Element) => el.getAttribute("aria-label") ?? el.textContent;

export function EntrySheet({
  id,
  onClose,
  opener,
}: {
  id: number | null;
  onClose: () => void;
  /** What opened it, to give the focus back to. */
  opener: RefObject<HTMLElement | null>;
}) {
  const { t } = useTranslation();
  const { can, data: user } = useAuth();
  const isAdmin = can("admin");
  const query = useHardwareEntry(id);
  const hardware = id === null ? null : (query.data ?? null);
  const [open, setOpen] = useState<Open>(null);
  /** The button that opened a form, by name: the sheet's are new ones after it. */
  const from = useRef<string | null>(null);
  const show = (form: Open) => {
    from.current = document.activeElement && nameOf(document.activeElement);
    setOpen(form);
  };
  const uploads = useUploads();
  const [removing, setRemoving] = useState<HardwareSource | "entry" | null>(null);
  const deleteSource = useDeleteSource(id ?? 0);
  const deleteEntry = useDeleteHardware();
  const refused = (error: unknown) => toast.error(failure(error, t("hardwarePage.saveFailed")));
  const files = removing && removing !== "entry" ? (hardware?.files.filter((f) => f.source_id === removing.id).length ?? 0) : 0;

  return (
    <>
      {/* Forms sit below a sheet, so it steps aside while one is open. */}
      <Sheet open={id !== null && !open} onOpenChange={(next) => !next && onClose()}>
        <SheetContent
          side="right"
          className="w-full sm:max-w-lg"
          onOpenAutoFocus={(event) => {
            const sheet = event.currentTarget as HTMLElement;
            const back = from.current && [...sheet.querySelectorAll("button")].find((b) => nameOf(b) === from.current);
            from.current = null;
            if (!back) return;
            event.preventDefault();
            back.focus();
          }}
          onCloseAutoFocus={(event) => {
            // Not while only stepping aside for a form.
            if (id !== null || !opener.current?.isConnected) return;
            event.preventDefault();
            opener.current.focus();
          }}
        >
          <SheetHeader className="pr-8">
            <SheetTitle className="break-words">{hardware?.name ?? t("hardwarePage.field.part")}</SheetTitle>
            <SheetDescription>
              {hardware
                ? (hardware.standard ?? (hardware.spec.category === "custom" ? hardware.spec.kind : t(`guideEditor.option.${hardware.category}`)))
                : query.isError
                  ? failure(query.error, t("hardwarePage.loadFailed"))
                  : t("common.loading")}
            </SheetDescription>
          </SheetHeader>
          {hardware && (
            <div className="flex min-w-0 flex-col gap-4 overflow-y-auto">
              {hardware.notes && <p className="break-words">{hardware.notes}</p>}
              <section aria-label={t("hardwarePage.makers")}>
                <div className="flex items-center justify-between gap-2 pb-2">
                  <h3 className="font-semibold">{t("hardwarePage.makers")}</h3>
                  {can("inventory:write") && (
                    <Button type="button" variant="outline" size="sm" onClick={() => show({ kind: "source", source: null })}>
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
                              <Button type="button" variant="ghost" size="sm" aria-label={t("hardwarePage.editNamed", { name })} onClick={() => show({ kind: "source", source: s })}>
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
              <HardwareFiles hardware={hardware} uploads={uploads} onView={(sourceId) => show({ kind: "cad", sourceId })} />
              <Button type="button" variant="outline" className="shrink-0" onClick={() => show({ kind: "export" })}>
                {t("hardwareImport.export.button")}
              </Button>
              {hardware.can_edit && can("inventory:write") ? (
                <div className="flex gap-2">
                  <Button type="button" variant="outline" className="flex-1" onClick={() => show({ kind: "entry" })}>
                    {t("hardwarePage.editEntry")}
                  </Button>
                  <Button type="button" variant="destructive" className="flex-1" onClick={() => setRemoving("entry")}>
                    {t("hardwarePage.deleteEntry")}
                  </Button>
                </div>
              ) : (
                <p className="text-xs text-muted-foreground">{t("hardwarePage.onlyAdderEntry")}</p>
              )}
            </div>
          )}
        </SheetContent>
      </Sheet>
      {hardware && open?.kind === "source" && <SourceDialog hardwareId={hardware.id} source={open.source} onClose={() => setOpen(null)} />}
      {hardware && open?.kind === "entry" && <NewHardwareDialog editing={hardware} onClose={() => setOpen(null)} />}
      {hardware && open?.kind === "export" && <ExportDialog part={hardware.id} onClose={() => setOpen(null)} />}
      {hardware && open?.kind === "cad" && (
        <Suspense fallback={null}>
          <CadDialog hardware={hardware} sourceId={open.sourceId} onClose={() => setOpen(null)} />
        </Suspense>
      )}
      {hardware && removing && (
        <ConfirmDialog
          open
          onOpenChange={(next) => !next && setRemoving(null)}
          title={t("hardwarePage.removeTitle", { name: removing === "entry" ? hardware.name : makerName(t, removing) })}
          description={[files > 0 && t("hardwarePage.filesGo", { count: files }), t("hardwarePage.inUseRefused")].filter(Boolean).join(" ")}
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

import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { useAddToOrcaSlicer, useOpenFilesInOrcaSlicer, useOrcaSlicerSession } from "@/api/orcaslicer";
import type { FileOut } from "@/api/types";
import { usePortalContainer } from "@/lib/portalContainer";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { usePrinterChoice } from "@/components/orcaslicer/usePrinterChoice";
import { isInsecureOrcaSlicerContext, openOrcaSlicerWindow, readOrcaSlicerMode, type OrcaSlicerOpenMode } from "@/components/orcaslicer/orcaslicerNav";

function errorKey(e: unknown): string | null {
  if (!(e instanceof ApiError)) return null;
  switch (e.code) {
    case "orcaslicer_disabled":
      return "orcaslicer.errDisabled";
    case "launcher_unreachable":
      return "orcaslicer.errLauncher";
    case "launcher_busy":
    case "orcaslicer_busy":
      return "orcaslicer.errBusy";
    case "session_other_model":
      return "orcaslicer.errOtherModel";
    case "already_in_session":
      return "orcaslicer.errInSession";
    case "session_other_revision":
      return "orcaslicer.errOtherRevision";
    case "no_session":
      return "orcaslicer.errNoSession";
    default:
      return e.status === 400 ? "orcaslicer.errFormat" : null;
  }
}

export interface OrcaSlicerLauncher {
  launch: (files: FileOut[], mode?: OrcaSlicerOpenMode) => void;
  /** Adds files to the active same-model session, one at a time; toasts the outcome. */
  add: (files: FileOut[]) => void;
  dialog: ReactNode;
}

/** "Open in OrcaSlicer": confirms when it would replace a session (OrcaSlicer running, or a
 * different file set), opens the OrcaSlicer tab/window synchronously (before any await, so it
 * isn't pop-up blocked), then POSTs; a failed POST just toasts (the tab may be one the user
 * already had open). `add` feeds more files of the same model into the running session. */
export function useOrcaSlicerLauncher(slug: string, enabled: boolean): OrcaSlicerLauncher {
  const { t } = useTranslation();
  const open = useOpenFilesInOrcaSlicer(slug);
  const addMut = useAddToOrcaSlicer(slug);
  const session = useOrcaSlicerSession({ enabled });
  const { selectedId: printerId } = usePrinterChoice(enabled);
  const container = usePortalContainer();
  const [pending, setPending] = useState<{ files: FileOut[]; mode: OrcaSlicerOpenMode } | null>(null);

  function fail(e: unknown, fallback: string) {
    const key = errorKey(e);
    toast.error(key ? t(key) : e instanceof ApiError ? e.detail : fallback);
  }

  function warnRemoved(keys: string[] | undefined) {
    if (keys?.length) toast.warning(t("orcaslicer.removedSettings", { keys: keys.join(", ") }), { duration: 15_000 });
  }

  function run(files: FileOut[], mode: OrcaSlicerOpenMode) {
    if (isInsecureOrcaSlicerContext()) toast.warning(t("orcaslicer.insecure"));
    // A pop-out's click activates the pop-out, not the main window: open through its window.
    const view = container?.ownerDocument.defaultView;
    const host = view && !view.closed ? view : window;
    if (!openOrcaSlicerWindow(mode, host)) toast.warning(t("orcaslicer.popupBlocked"));
    open.mutate(
      { fileIds: files.map((f) => f.id), printerId },
      {
        onSuccess: (out) => {
          toast.success(out.files.length === 1 ? t("orcaslicer.opening", { name: out.files[0].name }) : t("orcaslicer.openingFiles", { count: out.files.length }));
          warnRemoved(out.removed_settings);
        },
        onError: (e) => fail(e, t("orcaslicer.errGeneric")),
      },
    );
  }

  function launch(files: FileOut[], mode: OrcaSlicerOpenMode = readOrcaSlicerMode()) {
    if (files.length === 0) return;
    const s = session.data;
    const same = !!s && s.files.length === files.length && files.every((f) => s.files.some((sf) => sf.id === f.id));
    if (s && (s.orcaslicer_running || !same)) setPending({ files, mode });
    else run(files, mode);
  }

  async function add(files: FileOut[]) {
    let added = 0;
    let last: "handoff" | "import" = "handoff";
    let preload: string | null = null;
    const removed = new Set<string>();
    for (const f of files) {
      try {
        const out = await addMut.mutateAsync(f.id);
        last = out.mode;
        preload = out.preload ?? preload;
        out.removed_settings?.forEach((k) => removed.add(k));
        added += 1;
      } catch (e) {
        fail(e, t("orcaslicer.errAdd"));
        break;
      }
    }
    if (added === 0) return;
    if (added > 1) toast.success(t("orcaslicer.addedMany", { count: added }));
    else toast.success(t(last === "import" ? "orcaslicer.addedImport" : "orcaslicer.addedHandoff"));
    warnRemoved([...removed].sort());
    // a running OrcaSlicer reads its filament config only at start (no relaunch endpoint to offer)
    if (last === "handoff" && preload === "applied") toast.info(t("orcaslicer.filamentsNextLaunch"));
  }

  const dialog = (
    <ConfirmDialog
      open={pending !== null}
      onOpenChange={(o) => {
        if (!o) setPending(null);
      }}
      title={t("orcaslicer.replaceTitle")}
      description={t("orcaslicer.replaceDesc")}
      confirmLabel={t("orcaslicer.replaceConfirm")}
      onConfirm={() => {
        if (pending) run(pending.files, pending.mode);
        setPending(null);
      }}
    />
  );
  return { launch, add: (files) => void add(files), dialog };
}

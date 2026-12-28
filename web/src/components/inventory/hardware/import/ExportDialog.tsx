/** Export what is ticked, what a search matches, the whole catalogue or one part, as a pack. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "@/api/client";
import { useExportCount } from "@/api/hardware";
import type { HardwareExportFiles, HardwareExportIn, HardwareExportMatch } from "@/api/types";
import { COMPACT } from "@/components/guide-editor/fields";
import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { humanizeBytes } from "@/lib/format";
import { failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";

function save(url: string) {
  const a = document.createElement("a");
  a.href = url;
  a.download = "hardware-pack.zip";
  a.click();
}

/** A choice goes in a body: thousands of ids don't fit an address. */
async function saveChosen(body: HardwareExportIn) {
  const response = await fetch("/api/hardware/export", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(response.status, `HTTP ${response.status}`);
  const url = URL.createObjectURL(await response.blob());
  save(url);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

type What = "selected" | "matching" | "all";

export function ExportDialog({
  selected = null,
  match = null,
  part,
  onClose,
}: {
  /** What is ticked; null: nothing. */
  selected?: HardwareExportIn | null;
  /** The search and filters; null: none are set. */
  match?: HardwareExportMatch | null;
  /** This one part, with no choice of parts. */
  part?: number;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [what, setWhat] = useState<What>(selected ? "selected" : "all");
  const [files, setFiles] = useState<HardwareExportFiles>("all");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const choice: HardwareExportIn =
    part !== undefined ? { ids: [part] } : what === "selected" && selected ? selected : what === "matching" && match ? { match } : {};
  const body = { ...choice, files };
  const count = useExportCount(body);
  const run = async () => {
    setError(null);
    // All of it streams to disk as it comes.
    if (part === undefined && what === "all") {
      save(`/api/hardware/export?files=${files}`);
      return onClose();
    }
    setBusy(true);
    try {
      await saveChosen(body);
      onClose();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  // Not the numbers of the choice before.
  const found = count.isPlaceholderData ? undefined : count.data;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("hardwareImport.export.title")}</DialogTitle>
          <DialogDescription>{t("hardwareImport.export.desc")}</DialogDescription>
        </DialogHeader>
        {part === undefined && (
          <div className="flex items-center gap-2">
            <Label htmlFor="export-what" className="w-24 shrink-0">{t("hardwareImport.export.what")}</Label>
            <select id="export-what" className={cn(nativeSelectClass, "min-w-0 flex-1")} value={what} onChange={(e) => setWhat(e.target.value as What)}>
              <option value="selected" disabled={!selected}>{t("hardwareImport.export.selected")}</option>
              <option value="matching" disabled={!match}>{t("hardwareImport.export.matching")}</option>
              <option value="all">{t("hardwareImport.export.all")}</option>
            </select>
          </div>
        )}
        <div className="flex items-center gap-2">
          <Label htmlFor="export-files" className="w-24 shrink-0">{t("hardwareImport.export.files")}</Label>
          <select id="export-files" className={cn(nativeSelectClass, COMPACT)} value={files} onChange={(e) => setFiles(e.target.value as HardwareExportFiles)}>
            <option value="none">{t("hardwareImport.export.filesNone")}</option>
            <option value="cad">{t("hardwareImport.export.filesCad")}</option>
            <option value="all">{t("hardwareImport.export.filesAll")}</option>
          </select>
        </div>
        <p role="status" className="min-h-5 text-sm text-muted-foreground tabular-nums">
          {count.isError
            ? ""
            : found
              ? [
                  t("hardwareImport.export.countParts", { count: found.parts }),
                  t("hardwareImport.export.countFiles", { count: found.files }),
                  humanizeBytes(found.bytes),
                ].join(" · ")
              : t("hardwareImport.export.counting")}
        </p>
        <p className="min-h-5 text-sm text-muted-foreground">
          {found?.sourced ? t("hardwareImport.export.sourced", { count: found.sourced }) : ""}
        </p>
        <p role="alert" className="min-h-5 text-destructive">
          {error || count.error ? failure(error ?? count.error, t("hardwareImport.export.failed")) : ""}
        </p>
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="outline">{t("common.cancel")}</Button>
          </DialogClose>
          <Button type="button" disabled={busy} onClick={() => void run()}>{t("hardwareImport.export.go")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

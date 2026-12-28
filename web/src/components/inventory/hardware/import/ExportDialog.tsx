/** Export all of the catalogue, or what is ticked, as a pack. */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { api, ApiError } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { nativeSelectClass } from "@/components/ui/native-select";
import { Label } from "@/components/ui/label";
import { failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";

function save(url: string) {
  const a = document.createElement("a");
  a.href = url;
  a.download = "hardware-pack.zip";
  a.click();
}

/** Ticked ids go in a body: thousands of them don't fit an address. */
async function saveTicked(ids: number[], files: boolean) {
  const response = await fetch("/api/hardware/export", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ids, files }),
  });
  if (!response.ok) throw new ApiError(response.status, `HTTP ${response.status}`);
  const url = URL.createObjectURL(await response.blob());
  save(url);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ExportDialog({ ticked, onClose }: { ticked: number[]; onClose: () => void }) {
  const { t } = useTranslation();
  const [what, setWhat] = useState(ticked.length ? "ticked" : "all");
  const [files, setFiles] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const ids = what === "ticked" ? ticked : undefined;
  const { data: sourced } = useQuery({
    queryKey: ["hardware", "export-sourced", ids ?? "all"],
    queryFn: () => api.post<{ files: number }>("/hardware/export/sourced", ids ? { ids } : {}),
  });
  const run = async () => {
    setError(null);
    // All of it streams to disk as it comes.
    if (what === "all") {
      save(`/api/hardware/export?files=${files}`);
      return onClose();
    }
    setBusy(true);
    try {
      await saveTicked(ticked, files);
      onClose();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("hardwareImport.export.title")}</DialogTitle>
          <DialogDescription>{t("hardwareImport.export.desc")}</DialogDescription>
        </DialogHeader>
        <div className="flex items-center gap-2">
          <Label htmlFor="export-what" className="w-24 shrink-0">{t("hardwareImport.export.what")}</Label>
          <select id="export-what" className={cn(nativeSelectClass, "w-full")} value={what} onChange={(e) => setWhat(e.target.value)}>
            <option value="all">{t("hardwareImport.export.all")}</option>
            <option value="ticked" disabled={!ticked.length}>
              {ticked.length ? t("hardwareImport.export.ticked", { count: ticked.length }) : t("hardwareImport.export.noneTicked")}
            </option>
          </select>
        </div>
        <div className="flex items-center gap-2">
          <Label htmlFor="export-files" className="w-24 shrink-0">{t("hardwareImport.export.files")}</Label>
          <Checkbox id="export-files" checked={files} onCheckedChange={(v) => setFiles(v === true)} />
        </div>
        <p className="min-h-5 text-muted-foreground">
          {files && sourced?.files ? t("hardwareImport.export.sourced", { count: sourced.files }) : ""}
        </p>
        <p role="alert" className="min-h-5 text-destructive">{error ? failure(error, t("hardwareImport.export.failed")) : ""}</p>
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

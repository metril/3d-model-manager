/**
 * "Slice" action for an unsliced source file (Files tab rows, model header):
 * opens the recipe picker and starts a slice-only job. Self-hides unless the
 * slicer is configured, the viewer may print, and the file is a format the
 * sidecar accepts.
 */
import { useState } from "react";
import { ScissorsIcon } from "lucide-react";

import { useAuth } from "@/api/auth";
import { useFeatures } from "@/api/features";
import { useQueuePipelines } from "@/api/pipelines";
import type { FileOut } from "@/api/types";
import { SliceDialog } from "@/components/slice/SliceDialog";
import { isSliceable } from "@/components/slice/sliceable";
import { Button } from "@/components/ui/button";
import { useTranslation } from "react-i18next";

export function SliceFileButton({
  file,
  size = "icon-sm",
  modelSlug,
  initialPlate,
  queueOnly = false,
  className,
}: {
  file: Pick<FileOut, "id" | "rel_path" | "format" | "verified_at">;
  size?: "icon-sm" | "default";
  modelSlug?: string;
  initialPlate?: number | null;
  /** For someone who can't slice this model: run a queue pipeline instead. */
  queueOnly?: boolean;
  /** Of the labelled button. */
  className?: string;
}) {
  const { t } = useTranslation();
  const features = useFeatures();
  const { can } = useAuth();
  const [open, setOpen] = useState(false);
  const usable = !!features.data?.slicer_configured && can("printers:print") && isSliceable(file);
  const queuePipelines = useQueuePipelines(queueOnly && usable);
  if (!usable || (queueOnly && queuePipelines.length === 0)) return null;
  return (
    <>
      {size === "default" ? (
        <Button type="button" variant="outline" className={className} onClick={() => setOpen(true)}>
          <ScissorsIcon className="size-4" />
          {t(queueOnly ? "sliceFile.queuePipeline" : "sliceFile.slice")}
        </Button>
      ) : (
        <Button type="button" variant="ghost" size="icon-sm" aria-label={t("sliceFile.sliceFile", { path: file.rel_path })} onClick={() => setOpen(true)}>
          <ScissorsIcon className="size-4" />
        </Button>
      )}
      <SliceDialog open={open} onOpenChange={setOpen} file={file} modelSlug={modelSlug} initialPlate={initialPlate} queueOnly={queueOnly} />
    </>
  );
}

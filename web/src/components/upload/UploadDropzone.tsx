import { useRef, useState } from "react";
import { UploadCloudIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { UploadQueueItem } from "@/components/upload/UploadQueueItem";
import { useUploadQueue, type UploadTarget } from "@/hooks/useUploadQueue";
import { resolveDroppedFiles } from "@/lib/droppedFiles";

export { TerminalEventMap, type UploadTarget } from "@/hooks/useUploadQueue";

export interface UploadDropzoneProps {
  /** Resolves the target for the CURRENT batch; called once per "Upload" click, not once per
   * file. Returning `null` silently aborts the batch. */
  resolveTarget: () => Promise<UploadTarget | null>;
  /** Extra external condition that also disables the Upload button. */
  disabled?: boolean;
  /** Invoked once after a batch's upload loop finishes (not once per file). */
  onUploadComplete?: () => void;
  /** Mirrors this component's internal `isUploading` state to the caller. */
  onUploadingChange?: (isUploading: boolean) => void;
  /** Folder every added file lands in; applied when files are added. */
  relPathPrefix?: string;
}

/**
 * Reusable drag/drop file queue + "Upload" trigger. The queue/job tracking lives in
 * `useUploadQueue`; this component is the dashed dropzone + queue list UI around it.
 */
export function UploadDropzone({ resolveTarget, disabled, onUploadComplete, onUploadingChange, relPathPrefix }: UploadDropzoneProps) {
  const { t } = useTranslation();
  const q = useUploadQueue({ resolveTarget, onUploadComplete, onUploadingChange, relPathPrefix });
  const dragDepth = useRef(0);
  const [dragActive, setDragActive] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  async function handleDrop(event: React.DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragActive(false);
    q.addFiles(await resolveDroppedFiles(event.dataTransfer));
  }

  return (
    <div className="space-y-3">
      <div
        onDragEnter={() => {
          dragDepth.current += 1;
          setDragActive(true);
        }}
        onDragOver={(event) => {
          event.preventDefault();
          setDragActive(true);
        }}
        // Child elements fire their own enter/leave pairs: count depth so the
        // highlight only clears when the pointer really leaves the zone.
        onDragLeave={() => {
          dragDepth.current = Math.max(0, dragDepth.current - 1);
          if (dragDepth.current === 0) setDragActive(false);
        }}
        onDrop={(event) => {
          dragDepth.current = 0;
          void handleDrop(event);
        }}
        className={`flex flex-col items-center gap-2 rounded-xl border-2 border-dashed p-10 text-center transition-colors ${
          dragActive ? "border-primary bg-primary/5" : "border-border"
        }`}
      >
        <UploadCloudIcon className="size-8 text-muted-foreground" />
        <p className="text-sm text-muted-foreground">{t("upload.dropHint")}</p>
        <Button type="button" variant="outline" onClick={() => fileInputRef.current?.click()}>
          {t("upload.browse")}
        </Button>
        <input
          ref={fileInputRef}
          type="file"
          multiple
          hidden
          onChange={(event) => {
            q.addPicked(event.target.files);
            event.target.value = "";
          }}
        />
      </div>

      {q.queue.length > 0 && (
        <div className="space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold">{t("upload.queue", { count: q.queue.length })}</h3>
            <div className="flex gap-2">
              {q.isUploading && (
                <Button type="button" variant="outline" onClick={q.cancelAll}>
                  {t("common.cancel")}
                </Button>
              )}
              <Button type="button" onClick={() => void q.start()} disabled={disabled || q.isUploading || q.pendingCount === 0}>
                {q.isUploading ? t("upload.uploading") : `${t("upload.upload")} ${q.pendingCount || ""}`.trim()}
              </Button>
            </div>
          </div>
          <div className="space-y-2">
            {q.queue.map((item) => (
              <UploadQueueItem
                key={item.id}
                item={item}
                onRelPathChange={(relPath) => q.updateItem(item.id, { relPath })}
                onRemove={() => q.removeItem(item.id)}
                onUploadAnyway={() => q.uploadAnyway(item)}
                onCancel={() => q.cancelItem(item)}
                onRetry={() => q.retry(item)}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

import { useState } from "react";
import { Loader2Icon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { FormatIcon } from "@/components/FormatIcon";
import { cn } from "@/lib/utils";
import type { FileOut } from "@/api/types";

/** Row thumbnail. A file that is still being processed shows a spinner over it. */
export function FileThumb({ file, className }: { file: FileOut; className?: string }) {
  const { t } = useTranslation();
  const [errored, setErrored] = useState(false);
  const processing = !file.verified_at;

  const inner =
    file.thumb_ready && !errored ? (
      <img
        src={`/api/blobs/${file.blob_hash}/thumb?size=256`}
        alt={file.rel_path}
        loading="lazy"
        className={cn("size-10 rounded object-cover", className)}
        onError={() => setErrored(true)}
      />
    ) : (
      <div className={cn("flex size-10 items-center justify-center rounded bg-muted text-muted-foreground", className)}>
        <FormatIcon format={file.format} className="size-5" />
      </div>
    );

  if (!processing) return inner;
  return (
    <div className="relative" role="status" aria-label={t("explorer.processing")}>
      {inner}
      <div className="absolute inset-0 flex items-center justify-center rounded bg-background/70">
        <Loader2Icon className="size-4 animate-spin text-primary" />
      </div>
    </div>
  );
}

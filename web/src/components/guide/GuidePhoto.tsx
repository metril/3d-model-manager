import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import type { FileOut } from "@/api/types";

/** A step's photo. The download route answers with an attachment, so opening one
 * uses the inline thumbnail route. SVG has no thumbnail, and only draws with its
 * own type: a data URL in an `<img>`, where scripts don't run. */
export function GuidePhoto({
  file,
  caption,
  onSettled,
}: {
  file: FileOut;
  caption?: string | null;
  /** For printing: loaded at once, told when it has loaded or failed, and
   * left out (caption kept) when it failed. */
  onSettled?: () => void;
}) {
  const { t } = useTranslation();
  const svg = file.rel_path.toLowerCase().endsWith(".svg");
  const drawing = useQuery({
    queryKey: ["guide-svg", file.id, file.blob_hash],
    queryFn: async ({ signal }) => {
      const response = await fetch(`/api/files/${file.id}/download`, { credentials: "include", signal });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(await response.text())}`;
    },
    enabled: svg,
    staleTime: Infinity,
  });
  const preview = !svg && file.thumb_ready ? `/api/blobs/${file.blob_hash}/thumb?size=1024` : null;
  const src = svg ? drawing.data : (preview ?? `/api/files/${file.id}/download`);
  const [broken, setBroken] = useState(false);
  const failed = onSettled !== undefined && (broken || drawing.isError);
  useEffect(() => {
    if (failed) onSettled();
  }, [failed, onSettled]);
  const image = failed ? null : (
    <img
      src={src}
      alt={caption || t("guidePage.photo")}
      loading={onSettled ? "eager" : "lazy"}
      onLoad={onSettled}
      onError={onSettled && (() => setBroken(true))}
      className="aspect-4/3 w-full rounded-md border border-border object-cover"
    />
  );
  return (
    <figure className="min-w-0">
      {preview ? (
        <a href={preview} target="_blank" rel="noreferrer">
          {image}
        </a>
      ) : (
        image
      )}
      {caption && <figcaption className="mt-1 text-xs text-muted-foreground">{caption}</figcaption>}
    </figure>
  );
}

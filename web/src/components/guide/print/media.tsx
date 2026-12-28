/** A step picture and a photo that report when they have loaded or failed. */
import { useCallback, useContext, useEffect, useState } from "react";

import type { FileOut } from "@/api/types";
import { GuidePhoto } from "@/components/guide/GuidePhoto";
import { PrintContext } from "./context";

export function StepPicture({ url, alt }: { url: string; alt: string }) {
  const { settled, queue } = useContext(PrintContext)!;
  const [src, setSrc] = useState<string | null>();
  useEffect(() => {
    const abort = new AbortController();
    let made: string | undefined;
    void queue(url, abort.signal).then((blob) => {
      if (abort.signal.aborted) return;
      if (blob) setSrc((made = URL.createObjectURL(blob)));
      else {
        setSrc(null);
        settled.add(url);
      }
    });
    return () => {
      abort.abort();
      if (made) URL.revokeObjectURL(made);
      settled.delete(url);
    };
  }, [url, queue, settled]);

  if (src === null) return null;
  return (
    // Its place is kept while it loads.
    <div className="aspect-square w-full overflow-hidden rounded-md border border-border">
      {src && (
        <img
          src={src}
          alt={alt}
          className="size-full object-contain"
          onLoad={() => settled.add(url)}
          onError={() => {
            setSrc(null);
            settled.add(url);
          }}
        />
      )}
    </div>
  );
}

export function PrintPhoto({ id, file, caption }: { id: string; file: FileOut; caption?: string | null }) {
  const { settled } = useContext(PrintContext)!;
  const done = useCallback(() => settled.add(id), [id, settled]);
  useEffect(() => () => settled.delete(id), [id, settled]);
  return <GuidePhoto file={file} caption={caption} onSettled={done} />;
}

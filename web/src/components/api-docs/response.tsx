/** The answer to the last Send. */
import { useCallback } from "react";
import { useTranslation } from "react-i18next";

import type { Reply } from "@/components/api-docs/request";
import { cn } from "@/lib/utils";

/** A ref that points an element at the blob and revokes the URL when it goes. */
function useBlobRef(blob: Blob | undefined, attribute: "src" | "href") {
  return useCallback(
    (element: Element | null) => {
      if (!element || !blob) return;
      const url = URL.createObjectURL(blob);
      element.setAttribute(attribute, url);
      return () => URL.revokeObjectURL(url);
    },
    [blob, attribute],
  );
}

export function LiveResponse({ reply }: { reply: Reply | null }) {
  const { t } = useTranslation();
  const imageRef = useBlobRef(reply?.image, "src");
  const fileRef = useBlobRef(reply?.download?.blob, "href");
  return (
    <div className="flex min-w-0 flex-[1_1_20rem] flex-col gap-2" aria-live="polite">
      <div className="flex min-h-7 items-center justify-between gap-2">
        <h3 className="font-semibold">{t("apiDocs.response")}</h3>
        {reply && reply.status > 0 && (
          <span className={cn(reply.status < 300 ? "text-success" : "text-destructive")}>
            {reply.status} {reply.statusText}
          </span>
        )}
      </div>
      {!reply ? (
        <p className="text-sm text-muted-foreground">{t("apiDocs.noResponse")}</p>
      ) : reply.status === 0 ? (
        <p className="text-sm text-destructive">{t("apiDocs.failed")}</p>
      ) : (
        <>
          {reply.retryAfter && <p className="text-sm">{t("apiDocs.retryAfter", { seconds: reply.retryAfter })}</p>}
          {reply.image && <img ref={imageRef} alt={t("apiDocs.imageAlt")} className="max-w-full rounded-lg" />}
          {reply.download && (
            <a ref={fileRef} href="#" download={reply.download.name} className="text-primary underline">
              {t("apiDocs.download")} {reply.download.name}
            </a>
          )}
          {reply.text && (
            <pre
              tabIndex={0}
              className="max-h-96 overflow-auto rounded-lg border border-border bg-background px-3 py-2 font-mono text-[13px] whitespace-pre-wrap [overflow-wrap:anywhere]"
            >
              {reply.text}
            </pre>
          )}
        </>
      )}
    </div>
  );
}

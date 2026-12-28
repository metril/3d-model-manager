import { useState } from "react";
import { ChevronDownIcon, ChevronRightIcon, TriangleAlertIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useGuideWarnings } from "@/api/guides";
import type { GuideOutline } from "@/api/types";
import { Button } from "@/components/ui/button";

/** The guide's likely mistakes, for people who can fix them; read when opened. */
export function GuideWarnings({ guide }: { guide: GuideOutline }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const count = guide.warning_count;
  const shown = guide.can_edit && count !== 0;
  const query = useGuideWarnings(guide.revision_id, shown && open);
  if (!shown) return null;
  return (
    <section aria-label={t("guidePage.warnings")} className="rounded-md border border-border bg-muted/50 p-2">
      <h3 className="text-xs font-medium">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex min-h-7 w-full items-center gap-1.5 rounded-sm text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <TriangleAlertIcon className="size-3.5 shrink-0" aria-hidden />
          <span className="min-w-0 flex-1">{t("guidePage.warnings")}</span>
          {/* Its width is kept, so a new count moves nothing. */}
          <span className="w-14 text-right tabular-nums">{count ?? "…"}</span>
          {open ? <ChevronDownIcon className="size-3.5" aria-hidden /> : <ChevronRightIcon className="size-3.5" aria-hidden />}
        </button>
      </h3>
      {open && (
        <>
          <ul className="mt-1 list-disc pl-5 text-xs break-words text-muted-foreground">
            {query.data?.pages.flatMap((page) =>
              page.warnings.map((warning, i) => <li key={`${page.next_cursor}:${i}`}>{warning.message}</li>),
            )}
          </ul>
          {(query.hasNextPage || query.isError) && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="mt-1"
              disabled={query.isFetching}
              onClick={() => void (query.hasNextPage ? query.fetchNextPage() : query.refetch())}
            >
              {query.isError ? t("common.retry") : t("guidePage.loadMore")}
            </Button>
          )}
        </>
      )}
    </section>
  );
}

/** Delete what is ticked, after listing what goes and what stays. */
import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { useDeleteMany, useDeletePreview } from "@/api/hardware";
import type { HardwareDeleteIn, HardwareDeleteOut } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { ROW_LINE } from "@/components/ui/row-line";
import { failure } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { Heading, LoadMore } from "./shared";

const WHY = ["not_yours", "in_guide", "in_stock"] as const;
/** The heading and every row share it. */
const COLUMNS = "grid grid-cols-[minmax(0,1fr)_5.5rem] items-center gap-x-2 px-2";

export function BulkDeleteDialog({
  chosen,
  onClose,
  onDone,
  focusAfter,
}: {
  chosen: HardwareDeleteIn;
  onClose: () => void;
  onDone: () => void;
  /** Where focus goes once the parts, and the button that opened this, are gone. */
  focusAfter: React.RefObject<HTMLElement | null>;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const preview = useDeletePreview(chosen);
  const remove = useDeleteMany();
  const done = useRef(false);
  const pages = preview.data?.pages ?? [];
  const digest = pages[0]?.digest;
  const [seen, setSeen] = useState(digest);
  const [changed, setChanged] = useState(false);
  if (digest && digest !== seen) {
    setSeen(digest);
    if (seen) setChanged(true);
  }
  // Pages of two different answers are no list to confirm.
  const mixed = pages.some((page) => page.digest !== digest);
  const again = () => void queryClient.resetQueries({ queryKey: ["hardware", "delete-preview", chosen] });
  const kept = (of: HardwareDeleteOut) => {
    const reasons = WHY.filter((why) => of.kept[why]).map((why) => t(`hardwarePage.bulkDelete.${why}`, { count: of.kept[why] }));
    return reasons.length ? ` ${t("hardwarePage.bulkDelete.kept", { reasons: reasons.join(", ") })}` : "";
  };
  // A list being taken again is not one to act on; a next page is no such thing.
  const current = !mixed && !(preview.isFetching && !preview.isFetchingNextPage);
  const found = current ? pages[0] : undefined;
  const items = pages.flatMap((page) => page.items);
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      destructive
      className="sm:max-w-md"
      title={t("hardwarePage.bulkDelete.title")}
      confirmLabel={t("common.delete")}
      confirmDisabled={!found?.deleted || changed}
      pending={remove.isPending}
      onCloseAutoFocus={(event) => {
        if (!done.current) return;
        event.preventDefault();
        focusAfter.current?.focus();
      }}
      onConfirm={() =>
        remove.mutate(
          { ...chosen, digest: found!.digest! },
          {
            onSuccess: (result) => {
              done.current = true;
              toast.success(t("hardwarePage.bulkDelete.done", { count: result.deleted }) + kept(result));
              onDone();
            },
            onError: (error) => {
              if (!(error instanceof ApiError && error.status === 409)) {
                toast.error(failure(error, t("hardwarePage.saveFailed")));
                return;
              }
              setChanged(true);
              again();
            },
          },
        )
      }
    >
      {/* One height throughout: the list takes what the lines above leave, so nothing else moves. */}
      <div className="flex h-[min(24rem,50dvh)] min-w-0 flex-col gap-2">
        <div role="alert" className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 empty:hidden">
          {preview.isError && !items.length ? (
            <span className="text-destructive">{failure(preview.error, t("hardwarePage.bulkDelete.failed"))}</span>
          ) : changed ? (
            <>
              <span className="text-destructive">{t("hardwarePage.bulkDelete.changed")}</span>
              <Button type="button" variant="outline" size="sm" disabled={!found} onClick={() => setChanged(false)}>
                {t("hardwarePage.bulkDelete.review")}
              </Button>
            </>
          ) : null}
        </div>
        <p role="status">
          {!found ? t("hardwarePage.bulkDelete.counting") : (found.deleted ? t("hardwarePage.bulkDelete.will", { count: found.deleted }) : t("hardwarePage.bulkDelete.none")) + kept(found)}
        </p>
        {!!found?.on_parts_lists && <p>{t("hardwarePage.bulkDelete.onLists", { count: found.on_parts_lists })}</p>}
        <div
          role="table"
          aria-label={t("hardwarePage.bulkDelete.list")}
          tabIndex={0}
          className="min-h-0 flex-1 overflow-y-auto [scrollbar-gutter:stable] rounded-lg border border-border focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
        >
          <Heading className={cn(COLUMNS, "sticky top-0 bg-popover py-1")}>
            <span role="columnheader">{t("hardwarePage.field.part")}</span>
            <span role="columnheader">{t("hardwarePage.bulkDelete.keptColumn")}</span>
          </Heading>
          {!mixed &&
            items.map((item) => (
              <div role="row" key={item.id} className={cn(COLUMNS, ROW_LINE, "min-h-8 py-1 last:border-b")}>
                <span role="cell" className={cn("min-w-0 break-words", item.why && "text-muted-foreground")}>
                  {item.name}
                </span>
                <span role="cell" className="text-xs text-muted-foreground">
                  {item.why ? t(`hardwarePage.bulkDelete.why.${item.why}`) : ""}
                </span>
              </div>
            ))}
          {mixed ? (
            <LoadMore more loading={preview.isFetching} failed onMore={again} />
          ) : (
            <LoadMore more={preview.hasNextPage} loading={preview.isFetching} failed={preview.isError} onMore={() => void preview.fetchNextPage()} />
          )}
        </div>
      </div>
    </ConfirmDialog>
  );
}

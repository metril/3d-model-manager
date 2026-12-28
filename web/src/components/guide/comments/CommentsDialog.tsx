/** Comments, newest first, read by page as the list is scrolled. */
import { useCallback, useMemo, useState, type FormEvent } from "react";
import { Loader2Icon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { useAddGuideComment, useGuideComments } from "@/api/guideComments";
import { useGuideOutline } from "@/api/guides";
import { Button } from "@/components/ui/button";
import { DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { can } from "@/lib/permissions";
import { CommentItem, type CommentEdit } from "./CommentItem";

export function CommentsDialog({
  revisionId,
  stepId,
  onStep,
  onClose,
}: {
  revisionId: number;
  stepId?: string;
  onStep?: (stepId: string) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const me = useAuth().data;
  const [state, setState] = useState<"open" | "resolved">("open");
  const query = useGuideComments(revisionId, state, stepId);
  const add = useAddGuideComment(revisionId);
  const [text, setText] = useState("");
  /** Comments being edited, held here so that they outlast their row: another
   * tab, or someone resolving one, takes it off the list. */
  const [edits, setEdits] = useState<ReadonlyMap<number, CommentEdit>>(new Map());
  const onEdit = useCallback(
    (id: number, edit: CommentEdit | null) =>
      setEdits((old) => {
        const next = new Map(old);
        if (edit) next.set(id, edit);
        else next.delete(id);
        return next;
      }),
    [],
  );

  const outline = useGuideOutline(revisionId).data;
  const steps = useMemo(
    () => new Map(outline?.sections.flatMap((s) => s.steps).map((step, i) => [step.id, { n: i + 1, title: step.title }])),
    [outline],
  );
  const all = query.data?.pages.flatMap((page) => page.items) ?? [];
  const gone = stepId || !outline ? [] : all.filter((c) => c.step_id !== null && !steps.has(c.step_id));
  const here = gone.length ? all.filter((c) => !gone.includes(c)) : all;

  const { fetchNextPage, hasNextPage, isFetching, isError } = query;
  // The button at the end presses itself once it is scrolled to.
  const more = useCallback(
    (node: HTMLButtonElement | null) => {
      const view = node?.ownerDocument.defaultView;
      if (!node || !view?.IntersectionObserver || isFetching || isError) return;
      const observer = new view.IntersectionObserver(
        (entries) => entries.some((e) => e.isIntersecting) && void fetchNextPage(),
        { root: node.closest("[data-comments]"), rootMargin: "200px" },
      );
      observer.observe(node);
      return () => observer.disconnect();
    },
    [fetchNextPage, isFetching, isError],
  );

  function post(event: FormEvent) {
    event.preventDefault();
    event.stopPropagation();
    add.mutate(
      { body: text.trim(), step_id: stepId },
      {
        onSuccess: () => {
          setText("");
          setState("open");
        },
      },
    );
  }

  const item = (comment: (typeof all)[number], where?: string, go?: () => void) => (
    <CommentItem
      key={comment.id}
      revisionId={revisionId}
      comment={comment}
      where={where}
      onWhere={go}
      edit={edits.get(comment.id)}
      onEdit={onEdit}
    />
  );
  const title = stepId ? steps.get(stepId) : undefined;

  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      dirty={text.trim() !== "" || [...edits.values()].some((e) => e.text !== e.was)}
      className="flex h-[min(40rem,85svh)] flex-col gap-3 sm:max-w-lg"
      aria-describedby={undefined}
    >
      <DialogHeader>
        <DialogTitle className="truncate pr-8 leading-snug">
          {title ? t("guideComments.stepTitle", title) : t("guideComments.title")}
        </DialogTitle>
      </DialogHeader>
      <div role="group" aria-label={t("guideComments.show")} className="flex gap-2">
        {(["open", "resolved"] as const).map((s) => (
          <Button
            key={s}
            type="button"
            className="w-[110px]"
            variant={state === s ? "secondary" : "ghost"}
            aria-pressed={state === s}
            onClick={() => setState(s)}
          >
            {t(`guideComments.${s}`)}
          </Button>
        ))}
      </div>
      <div data-comments className="min-h-0 flex-1 overflow-y-auto border-t border-border">
        {query.isLoading ? (
          <Skeleton className="mt-3 h-16 w-full" />
        ) : all.length === 0 && !query.isError ? (
          <p className="py-3 text-muted-foreground">{t(`guideComments.none.${state}`)}</p>
        ) : (
          <>
            <ul>
              {here.map((comment) => {
                if (stepId) return item(comment);
                const step = steps.get(comment.step_id ?? "");
                return item(
                  comment,
                  comment.step_id === null ? t("guideComments.wholeGuide") : step && t("guideComments.stepTitle", step),
                  step && onStep
                    ? () => {
                        onStep(comment.step_id!);
                        onClose();
                      }
                    : undefined,
                );
              })}
            </ul>
            {gone.length > 0 && (
              <section aria-label={t("guideComments.earlier")}>
                <h3 className="pt-3 text-xs font-semibold text-muted-foreground">{t("guideComments.earlier")}</h3>
                <ul>{gone.map((comment) => item(comment))}</ul>
              </section>
            )}
          </>
        )}
        {query.isError && (
          <div className="flex items-center gap-2 py-3 text-destructive">
            {t("guideComments.loadError")}
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void (hasNextPage ? fetchNextPage() : query.refetch())}
            >
              {t("common.retry")}
            </Button>
          </div>
        )}
        {hasNextPage && !query.isError && (
          <Button ref={more} type="button" variant="ghost" className="w-full" disabled={isFetching} onClick={() => void fetchNextPage()}>
            {isFetching && <Loader2Icon className="animate-spin" />}
            {t("guidePage.loadMore")}
          </Button>
        )}
      </div>
      {can(me, "library:write") && (
        <form onSubmit={post} className="flex items-end gap-2">
          <Textarea
            aria-label={t("guideComments.new")}
            placeholder={t("guideComments.new")}
            className="max-h-32 min-h-9 min-w-0 flex-1 py-1.5"
            rows={1}
            maxLength={2000}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <Button type="submit" className="w-[110px]" disabled={!text.trim() || add.isPending}>
            {t("guideComments.post")}
          </Button>
        </form>
      )}
    </FormDialog>
  );
}

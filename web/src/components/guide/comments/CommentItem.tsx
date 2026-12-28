import { useTranslation } from "react-i18next";

import { useDeleteGuideComment, usePatchGuideComment } from "@/api/guideComments";
import type { GuideComment } from "@/api/types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { ROW_LINE } from "@/components/ui/row-line";
import { cn } from "@/lib/utils";
import { Textarea } from "@/components/ui/textarea";
import { formatDateTime, formatRelativeTime } from "@/lib/format";

/** A comment's text being changed, and as it was when that began. */
export interface CommentEdit {
  text: string;
  was: string;
}

/** One comment. Its text is shown as written: never markup. */
export function CommentItem({
  revisionId,
  comment,
  where,
  onWhere,
  edit,
  onEdit,
}: {
  revisionId: number;
  comment: GuideComment;
  /** The step it is on, in the whole guide's list. */
  where?: string;
  onWhere?: () => void;
  /** Absent: not being edited. */
  edit?: CommentEdit;
  onEdit: (id: number, edit: CommentEdit | null) => void;
}) {
  const { t } = useTranslation();
  const patch = usePatchGuideComment(revisionId);
  const remove = useDeleteGuideComment(revisionId);
  const draft = edit?.text ?? null;
  const resolved = comment.resolved_at !== null;
  const name = (who: GuideComment["author"]) => who?.name ?? t("guideComments.someone");

  return (
    <li className={cn(ROW_LINE, "space-y-1 py-3")}>
      {where &&
        (onWhere ? (
          <button
            type="button"
            onClick={onWhere}
            className="block max-w-full truncate rounded-sm text-left text-xs text-primary underline-offset-2 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            {where}
          </button>
        ) : (
          <p className="truncate text-xs text-muted-foreground">{where}</p>
        ))}
      <p className="flex items-baseline gap-2 text-xs text-muted-foreground">
        <span className="min-w-0 truncate font-medium text-foreground">{name(comment.author)}</span>
        <time dateTime={comment.created_at} title={formatDateTime(comment.created_at)} className="shrink-0">
          {formatRelativeTime(comment.created_at)}
        </time>
      </p>
      {draft === null ? (
        <p className="break-words whitespace-pre-wrap">{comment.body}</p>
      ) : (
        <Textarea
          aria-label={t("guideComments.edit")}
          autoFocus
          maxLength={2000}
          value={draft}
          onChange={(e) => onEdit(comment.id, { was: edit!.was, text: e.target.value })}
        />
      )}
      {resolved && (
        <p className="text-xs text-muted-foreground">
          {t("guideComments.resolvedBy", { name: name(comment.resolved_by) })}
        </p>
      )}
      <div className="flex flex-wrap gap-1">
        {draft !== null ? (
          <>
            <Button
              type="button"
              size="sm"
              disabled={!draft.trim() || patch.isPending}
              onClick={() =>
                // Not `mutate`'s callback: the row may be gone by the answer.
                void patch.mutateAsync({ id: comment.id, body: draft.trim() }).then(
                  () => onEdit(comment.id, null),
                  () => {},
                )
              }
            >
              {t("common.save")}
            </Button>
            <Button type="button" variant="ghost" size="sm" onClick={() => onEdit(comment.id, null)}>
              {t("common.cancel")}
            </Button>
          </>
        ) : (
          <>
            {comment.can_resolve && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={patch.isPending}
                onClick={() => patch.mutate({ id: comment.id, resolved: !resolved })}
              >
                {t(resolved ? "guideComments.reopen" : "guideComments.resolve")}
              </Button>
            )}
            {comment.can_edit && (
              <Button type="button" variant="ghost" size="sm" onClick={() => onEdit(comment.id, { text: comment.body, was: comment.body })}>
                {t("common.edit")}
              </Button>
            )}
            {comment.can_delete && (
              <ConfirmDialog
                trigger={
                  <Button type="button" variant="ghost" size="sm" disabled={remove.isPending}>
                    {t("common.delete")}
                  </Button>
                }
                title={t("guideComments.deleteTitle")}
                confirmLabel={t("common.delete")}
                destructive
                onConfirm={() => remove.mutate(comment.id)}
              />
            )}
          </>
        )}
      </div>
    </li>
  );
}

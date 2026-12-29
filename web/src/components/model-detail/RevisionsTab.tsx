import { useTranslation } from "react-i18next";
import { useState } from "react";
import { ArrowRightIcon, ChevronDownIcon, ChevronRightIcon, GitCompareIcon, Trash2Icon } from "lucide-react";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import {
  useCreateRevisionNote,
  useDeleteRevisionNote,
  usePatchRevisionNote,
  useRevisionDetail,
  useRevisionDiff,
  useRevisions,
} from "@/api/library";
import { useRestoreRevisions, useTrashRevisions } from "@/api/trash";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { canEditModel } from "@/components/model-detail/permissions";
import { DiffView } from "@/components/model-detail/DiffView";
import { NoteItem } from "@/components/model-detail/NoteItem";
import { ExpandCollapseAll } from "@/components/ExpandCollapseAll";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { formatDateTime } from "@/lib/format";
import { isOwnerOrAdmin } from "@/lib/permissions";
import { useOpenMap } from "@/lib/useOpenMap";
import type { ModelDetail, RevisionSummary } from "@/api/types";

/** The selected revision's own assembly-thumbnail render (T2's per-revision
 * derivative, distinct from the model's gallery `cover`), as a small preview
 * next to the "Compare revisions" pickers below -- confirms which revision
 * is actually selected before reading the diff. Hides gracefully (renders
 * nothing) when the derivative isn't ready yet -- same 404-hides idiom as
 * `ModelCard`'s cover -- keyed by `revisionId` so a fresh selection gets a
 * fresh load attempt instead of staying hidden from a previous 404. */
function RevisionThumb({ revisionId }: { revisionId: number | undefined }) {
  const [errored, setErrored] = useState(false);

  if (revisionId === undefined || errored) return null;

  return (
    <img
      src={`/api/revisions/${revisionId}/assembly-thumb`}
      alt=""
      aria-hidden="true"
      data-testid="revision-thumb"
      className="size-12 shrink-0 rounded-md border border-border object-cover"
      onError={() => setErrored(true)}
    />
  );
}

function RevisionSelect({
  revisions,
  value,
  onChange,
  label,
}: {
  revisions: RevisionSummary[];
  value: number | undefined;
  onChange: (id: number) => void;
  label: string;
}) {
  return (
    // `aria-label` on `Select` itself (in addition to the real one on
    // `SelectTrigger` below) is a no-op on the real Radix root but lets a
    // jsdom test's native-<select> stand-in find this control by accessible
    // name (same reasoning as `StorageLocationBar.tsx`'s `Select`s).
    <Select
      aria-label={label}
      value={value ? String(value) : undefined}
      onValueChange={(next) => onChange(Number(next))}
    >
      <SelectTrigger aria-label={label}>
        <SelectValue placeholder={label} />
      </SelectTrigger>
      <SelectContent>
        {revisions.map((revision) => (
          <SelectItem key={revision.id} value={String(revision.id)}>
            #{revision.number} {revision.name ?? ""}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** Expandable per-revision notes section (SPEC "Data model": notes attach to
 * models *and* revisions). `RevisionSummary` (the history list) doesn't
 * carry notes, so this fetches `RevisionDetail` itself — eagerly, so the
 * "Notes (N)" count is accurate before the user expands anything. */
function RevisionNotes({
  revision,
  modelId,
  expanded,
  onToggle,
}: {
  revision: RevisionSummary;
  modelId: number;
  expanded: boolean;
  onToggle: () => void;
}) {
  const [draft, setDraft] = useState("");
  const { t } = useTranslation();
  const revisionDetail = useRevisionDetail(revision.id);
  const createNote = useCreateRevisionNote(revision.id);
  const patchNote = usePatchRevisionNote(revision.id);
  const deleteNote = useDeleteRevisionNote(revision.id);
  const { can, data: me } = useAuth();
  const canWrite = can("library:write");

  const notes = revisionDetail.data?.notes ?? [];
  const label = revisionDetail.data ? t("mdRevisions.notesCount", { n: notes.length }) : t("mdRevisions.notes");

  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body = draft.trim();
    if (!body) return;
    createNote.mutate({ model_id: modelId, revision_id: revision.id, body }, { onSuccess: () => setDraft("") });
  }

  return (
    <div className="mt-2">
      <button
        type="button"
        className="flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground hover:underline"
        aria-expanded={expanded}
        onClick={onToggle}
      >
        {expanded ? <ChevronDownIcon className="size-3.5" /> : <ChevronRightIcon className="size-3.5" />}
        {label}
      </button>

      {expanded ? (
        <div className="mt-2 space-y-3 border-l border-border pl-3">
          {canWrite ? <form onSubmit={handleSubmit} className="space-y-2">
            <Textarea
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              placeholder={t("mdRevisions.notePh")}
              rows={2}
              aria-label={t("mdRevisions.newNoteAria", { number: revision.number })}
            />
            <Button type="submit" size="sm" disabled={createNote.isPending || draft.trim().length === 0}>
              {t("mdRevisions.addNote")}
            </Button>
          </form> : null}

          {revisionDetail.isLoading ? (
            <p className="text-xs text-muted-foreground">{t("mdRevisions.loadingNotes")}</p>
          ) : notes.length === 0 ? (
            <p className="text-xs text-muted-foreground">{t("mdRevisions.noNotes")}</p>
          ) : (
            <ul className="space-y-3">
              {notes.map((note) => (
                <NoteItem
                  key={note.id}
                  note={note}
                  readOnly={!canWrite || !isOwnerOrAdmin(me, note.created_by_user_id)}
                  isSaving={patchNote.isPending}
                  onSave={(body, onSuccess) => patchNote.mutate({ id: note.id, body }, { onSuccess })}
                  onDelete={() => deleteNote.mutateAsync(note.id)}
                />
              ))}
            </ul>
          )}
        </div>
      ) : null}
    </div>
  );
}

/** Two versions side by side, starting from the newest change. */
function CompareDialog({ revisions }: { revisions: RevisionSummary[] }) {
  const { t } = useTranslation();
  const [chosenA, setDiffA] = useState<number>();
  const [chosenB, setDiffB] = useState<number>();
  // A chosen version can be trashed while this is mounted.
  const still = (id: number | undefined) => (revisions.some((r) => r.id === id) ? id : undefined);
  const diffA = still(chosenA) ?? revisions[1]?.id;
  const diffB = still(chosenB) ?? revisions[0]?.id;
  const [open, setOpen] = useState(false);
  const diffQuery = useRevisionDiff(open ? diffA : undefined, open ? diffB : undefined);
  const side = (label: string, value: number | undefined, onChange: (id: number) => void) => (
    <div className="min-w-0 space-y-1.5">
      <p className="text-sm font-medium">{label}</p>
      <div className="flex items-center gap-2 *:data-[slot=select-trigger]:min-w-0 *:data-[slot=select-trigger]:flex-1">
        <RevisionThumb key={value ?? "none"} revisionId={value} />
        <RevisionSelect revisions={revisions} value={value} onChange={onChange} label={label} />
      </div>
    </div>
  );
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button type="button" variant="outline" size="sm">
          <GitCompareIcon />
          {t("mdRevisions.compareShort")}
        </Button>
      </DialogTrigger>
      <DialogContent className="flex max-h-[85svh] flex-col sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{t("mdRevisions.compare")}</DialogTitle>
          <DialogDescription>{t("mdRevisions.compareDesc")}</DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-end gap-2">
          {side(t("mdRevisions.from"), diffA, setDiffA)}
          <ArrowRightIcon className="mb-2 size-4 text-muted-foreground" />
          {side(t("mdRevisions.to"), diffB, setDiffB)}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">{diffQuery.data ? <DiffView diff={diffQuery.data} /> : null}</div>
      </DialogContent>
    </Dialog>
  );
}

export function RevisionsTab({ model }: { model: ModelDetail }) {
  const revisionsQuery = useRevisions(model.id);
  const { t } = useTranslation();
  const revisions = revisionsQuery.data ?? [];
  const canEdit = canEditModel(useAuth(), model);
  const older = revisions.filter((revision) => revision.id !== model.current_revision?.id);
  const trash = useTrashRevisions(model.id);
  const restore = useRestoreRevisions();
  function moveToTrash(target: number | "older", ids: number[]) {
    trash.mutate(target, {
      onSuccess: () =>
        toast.success(t("mdHeader.movedToTrash"), {
          action: {
            label: t("mdHeader.undo"),
            onClick: () => restore.mutate(ids, { onSuccess: () => toast.success(t("mdHeader.restored")) }),
          },
        }),
    });
  }
  const { isOpen, toggle, openAll, closeAll, allOpen, allClosed } = useOpenMap(
    revisions.map((revision) => revision.id),
    false,
  );

  const historyList = (
    <ol className="space-y-4 border-l border-border pl-4">
      {revisions.map((revision) => (
        <li key={revision.id} className="relative">
          <span className="absolute top-1.5 -left-[21px] size-2.5 rounded-full bg-primary" />
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">#{revision.number}</span>
            {revision.name ? <span className="text-sm">{revision.name}</span> : null}
            {model.current_revision?.id === revision.id ? <Badge>{t("mdRevisions.current")}</Badge> : null}
            {canEdit && model.current_revision?.id !== revision.id ? (
              <ConfirmDialog
                trigger={
                  <Button type="button" variant="outline" size="sm" className="ml-auto" disabled={trash.isPending}>
                    <Trash2Icon />
                    {t("mdHeader.trash")}
                  </Button>
                }
                title={t("mdRevisions.trashTitle", { number: revision.number })}
                description={t("mdRevisions.trashDesc", { count: 1 })}
                confirmLabel={t("mdHeader.trash")}
                destructive
                onConfirm={() => moveToTrash(revision.id, [revision.id])}
              />
            ) : null}
          </div>
          {revision.note ? <p className="text-sm text-muted-foreground">{revision.note}</p> : null}
          <p className="text-xs text-muted-foreground">
            {formatDateTime(revision.created_at)} · {t("mdRevisions.files", { count: revision.file_count })}
          </p>
          <RevisionNotes
            revision={revision}
            modelId={model.id}
            expanded={isOpen(revision.id)}
            onToggle={() => toggle(revision.id)}
          />
        </li>
      ))}
    </ol>
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{t("mdRevisions.history")}</h3>
        <div className="flex flex-wrap items-center gap-2">
          {revisions.length > 0 ? (
            <ExpandCollapseAll
              label={t("mdRevisions.revisionNotes")}
              allOpen={allOpen}
              allClosed={allClosed}
              onExpandAll={openAll}
              onCollapseAll={closeAll}
            />
          ) : null}
          {revisions.length >= 2 ? <CompareDialog revisions={revisions} /> : null}
          {canEdit && older.length >= 2 ? (
            <ConfirmDialog
              trigger={
                <Button type="button" variant="outline" size="sm" disabled={trash.isPending}>
                  <Trash2Icon />
                  {t("mdRevisions.trashOlder")}
                </Button>
              }
              title={t("mdRevisions.trashOlderTitle", { count: older.length })}
              description={t("mdRevisions.trashDesc", { count: older.length })}
              confirmLabel={t("mdHeader.trash")}
              destructive
              onConfirm={() => moveToTrash("older", older.map((revision) => revision.id))}
            />
          ) : null}
        </div>
      </div>

      {historyList}
    </div>
  );
}

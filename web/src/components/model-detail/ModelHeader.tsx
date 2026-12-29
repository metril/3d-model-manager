import { closePrint, openPrint, usePrintDialogRequest } from "@/components/print/printDialogStore";
import { useTranslation } from "react-i18next";
import { useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "@tanstack/react-router";
import {
  ArchiveIcon,
  DownloadIcon,
  FileArchiveIcon,
  FolderInputIcon,
  FolderKanbanIcon,
  GitBranchPlusIcon,
  LayoutPanelLeftIcon,
  ListPlusIcon,
  PencilIcon,
  StarIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { useFeatures } from "@/api/features";
import { NewRevisionDialog } from "@/components/model-detail/NewRevisionDialog";
import { canEditModel, canSliceModel } from "@/components/model-detail/permissions";
import { useCanPrintModel } from "@/components/model-detail/useCanPrintModel";
import { useRestoreTrash } from "@/api/trash";
import { useArchiveModel, useDeleteModel, usePatchModel, useRedownloadModel } from "@/api/library";
import { useEnqueueModel } from "@/api/queue";
import { CategoryPicker } from "@/components/gallery/CategoryPicker";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { AddToProjectDialog } from "@/components/projects/AddToProjectDialog";
import { InlineEdit } from "@/components/InlineEdit";
import { useHotkeys } from "@/hooks/useHotkeys";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { useBuiltinSlicer } from "@/components/orcaslicer/useBuiltinSlicer";
import { OrcaSlicerSplitButton, SlicerButtonPlaceholder } from "@/components/orcaslicer/OrcaSlicerSplitButton";
import { isOrcaSlicerOpenable } from "@/api/orcaslicer";
import { OpenInSlicerButton } from "@/components/model-detail/OpenInSlicerButton";
import { SliceDialog } from "@/components/slice/SliceDialog";
import { SliceFileButton } from "@/components/slice/SliceFileButton";
import { pickSliceableFile } from "@/components/slice/sliceable";
import { PrintDialog } from "@/components/print/PrintDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { OverflowMenu } from "@/components/ui/overflow-menu";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { formatDateTime } from "@/lib/format";
import { byPickOrder, pickBestSlicerFile } from "@/lib/slicers";
import { useActiveViewerBlob, useSelectedPlate } from "@/components/viewer/plates";
import type { ModelDetail } from "@/api/types";

type RedownloadMode = "revision" | "replace";

/** "Re-download from source" (feat/import-fidelity T3, `POST
 * /models/{slug}/redownload`) -- an additive action, NOT gated behind edit
 * mode (same posture as "Add to queue"), reached via the header's "More
 * actions" overflow menu. Its menu item is disabled for a model with no
 * resolvable import source (`check_redownload_source` on the backend 409s
 * for the same reason) rather than opening a dialog that would just fail. */
function RedownloadDialog({
  model,
  open,
  onOpenChange,
}: {
  model: ModelDetail;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [mode, setMode] = useState<RedownloadMode>("revision");
  const { t } = useTranslation();
  const redownload = useRedownloadModel(model.slug);

  function handleStart() {
    redownload.mutate(
      { mode },
      {
        onSuccess: () => {
          onOpenChange(false);
          toast.success(t("mdHeader.redownloadStarted"));
        },
      },
    );
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) setMode("revision");
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("mdHeader.redownloadTitle")}</DialogTitle>
          <DialogDescription>
            {t("mdHeader.redownloadDesc")}
          </DialogDescription>
        </DialogHeader>
        <RadioGroup
          value={mode}
          onValueChange={(next) => setMode(next as RedownloadMode)}
          className="py-2"
        >
          <div className="flex items-center gap-2">
            <RadioGroupItem value="revision" id="redownload-mode-revision" />
            <Label htmlFor="redownload-mode-revision" className="font-normal">
              {t("mdHeader.modeRevision")}
            </Label>
          </div>
          <div className="flex items-center gap-2">
            <RadioGroupItem value="replace" id="redownload-mode-replace" />
            <Label htmlFor="redownload-mode-replace" className="font-normal">
              {t("mdHeader.modeReplace")}
            </Label>
          </div>
        </RadioGroup>
        <DialogFooter>
          <Button type="button" disabled={redownload.isPending} onClick={handleStart}>
            {redownload.isPending ? t("mdHeader.starting") : t("mdHeader.start")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function ModelHeader({
  model,
  editMode,
  onToggleEditMode,
  onOpenRelocate,
  layoutItems,
}: {
  model: ModelDetail;
  editMode: boolean;
  onToggleEditMode: () => void;
  onOpenRelocate: () => void;
  /** Items of the Layout submenu; only when the dockable layout is active. */
  layoutItems?: ReactNode;
}) {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const auth = useAuth();
  const { can } = auth;
  const canEdit = canEditModel(auth, model);
  const patchModel = usePatchModel(model.slug);
  const archiveModel = useArchiveModel(model.slug);
  const deleteModel = useDeleteModel(model.slug);
  const restoreTrash = useRestoreTrash();
  const enqueueModel = useEnqueueModel();

  const [redownloadOpen, setRedownloadOpen] = useState(false);
  const [revisionOpen, setRevisionOpen] = useState(false);
  // Below this the row is full: the menu has it.
  const wide = useMediaQuery("(min-width: 1024px)");
  const [projectOpen, setProjectOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const printRequest = usePrintDialogRequest();
  const [sliceOpen, setSliceOpen] = useState(false);
  const canRedownload = Boolean(model.source_site && model.source_url);
  const needsReview = model.review_state === "adopted";
  // P5 Task 11: the header's "Print…" opens the shared `PrintDialog` (see
  // `useCanPrintModel` for the gate).
  const features = useFeatures();
  const canPrint = useCanPrintModel(model);
  useEffect(() => () => closePrint(), []);

  // R9-C item 5: same mutation as the star button below.
  useHotkeys({ f: () => canEdit && patchModel.mutate({ favorite: !model.favorite }) });

  // R10-C: the header's "Open in slicer" split button targets the best
  // slicer-eligible (3mf/step/obj/stl/iges) stored file on the current
  // revision, per `SLICER_FORMAT_PRIORITY` -- there's no broader "primary
  // file" concept to hang this off of yet.
  const files = model.current_revision?.files ?? [];
  // The print profile shown in the viewer wins over the model's primary file.
  const viewerBlob = useActiveViewerBlob();
  const viewerFile = viewerBlob ? files.find((f) => f.blob_hash === viewerBlob) : undefined;
  const slicerFile =
    viewerFile && pickBestSlicerFile([viewerFile]) ? viewerFile : pickBestSlicerFile(files);
  const orcaFile =
    viewerFile && viewerFile.verified_at && isOrcaSlicerOpenable(viewerFile)
      ? viewerFile
      : slicerFile && isOrcaSlicerOpenable(slicerFile)
        ? slicerFile
        : [...files].sort(byPickOrder).find((f) => f.verified_at && isOrcaSlicerOpenable(f));
  const slicerButton = useBuiltinSlicer(orcaFile);
  const sliceableFile =
    viewerFile && pickSliceableFile([viewerFile]) ? viewerFile : pickSliceableFile(files);
  // The plate picked in the model viewer seeds the dialogs (only when it is this file's profile).
  const viewerPlate = useSelectedPlate(viewerBlob);
  const dialogPlate = sliceableFile && viewerBlob === sliceableFile.blob_hash ? viewerPlate : null;
  const canSlice = !!sliceableFile && !!features.data?.slicer_configured && canSliceModel(auth, model);

  return (
    <div className="space-y-3 border-b border-border pb-4">
      {/* The actions drop below the title when both don't fit. */}
      <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-start sm:justify-between sm:gap-4">
        <div className="min-w-0 space-y-2 sm:flex-[1_1_20rem]">
          {/* Keep the page's h1 in the heading outline even while the name
              is editable -- InlineEdit renders spans, so nesting it here is
              valid and screen readers still see a level-1 heading in both
              modes. */}
          <h1 className="text-2xl font-semibold">
            {editMode ? (
              <InlineEdit
                value={model.name}
                aria-label={t("mdHeader.name")}
                onSave={(name) => {
                  if (name) patchModel.mutate({ name });
                }}
                className="text-2xl font-semibold"
              />
            ) : (
              model.name
            )}
          </h1>
          <div className="flex flex-wrap items-center gap-2">
            {editMode ? (
              <CategoryPicker
                value={model.category_id ?? null}
                onChange={(categoryId) => patchModel.mutate({ category_id: categoryId })}
              />
            ) : model.category ? (
              <Badge variant="outline" className="gap-1">
                <span
                  aria-hidden="true"
                  className="size-1.5 rounded-full"
                  style={{ backgroundColor: model.category.color ?? undefined }}
                />
                {model.category.name}
              </Badge>
            ) : null}
            {model.is_archived ? <Badge variant="outline">{t("mdHeader.archived")}</Badge> : null}
            {needsReview ? (
              <Badge variant="secondary" className="gap-1 pr-1" data-testid="review-badge">
                {t("mdHeader.needsReview")}
                {canEdit ? <ConfirmDialog
                  trigger={
                    <button type="button" aria-label={t("mdHeader.dismissNeedsReview")} className="rounded-full hover:opacity-70">
                      <XIcon className="size-3" />
                    </button>
                  }
                  title={t("mdHeader.clearReviewTitle")}
                  confirmLabel={t("mdHeader.clear")}
                  onConfirm={() => patchModel.mutate({ review_state: null })}
                /> : null}
              </Badge>
            ) : null}
            {/* Not edit-gated -- a print history fact, not editable metadata,
                same treatment as the favorite star. */}
            {model.print_count > 0 ? (
              <Badge variant="secondary" title={t("mdHeader.lastPrinted", { date: formatDateTime(model.last_printed_at) })}>
                {t("mdHeader.printedCount", { n: model.print_count })}
              </Badge>
            ) : null}
          </div>
        </div>
        <div className="flex max-w-full flex-wrap items-center gap-2 sm:ml-auto sm:justify-end">
          {/* A star is a deliberate, always-live action -- not part of the
              edit gate the way name/description/tags/archive are. */}
          <Button
            type="button"
            variant="outline"
            size="icon"
            aria-label={model.favorite ? t("mdHeader.removeFav") : t("mdHeader.addFav")}
            aria-pressed={model.favorite}
            disabled={!canEdit}
            onClick={() => patchModel.mutate({ favorite: !model.favorite })}
          >
            <StarIcon className={model.favorite ? "fill-warning text-warning" : ""} />
          </Button>
          {slicerButton === "builtin" ? (
            <>
              <OrcaSlicerSplitButton file={orcaFile!} desktopFile={slicerFile} slug={model.slug} showLabel />
              {sliceableFile ? <SliceFileButton queueOnly={!canSlice} file={sliceableFile} size="default" modelSlug={model.slug} initialPlate={dialogPlate} /> : null}
            </>
          ) : slicerButton === "pending" ? (
            slicerFile || orcaFile ? <SlicerButtonPlaceholder /> : null
          ) : canSlice && slicerFile ? (
            // One split button for Slice + Open in slicer.
            <>
              <OpenInSlicerButton file={slicerFile} size="default" onSlice={() => setSliceOpen(true)} />
              <SliceDialog open={sliceOpen} onOpenChange={setSliceOpen} file={sliceableFile!} modelSlug={model.slug} initialPlate={dialogPlate} />
            </>
          ) : (
            <>
              {sliceableFile ? <SliceFileButton queueOnly={!canSlice} file={sliceableFile} size="default" modelSlug={model.slug} initialPlate={dialogPlate} /> : null}
              {slicerFile ? <OpenInSlicerButton file={slicerFile} size="default" /> : null}
            </>
          )}
          {canPrint ? (
            <>
              <Button type="button" onClick={() => openPrint({ fileId: dialogPlate && sliceableFile ? sliceableFile.id : null, plate: dialogPlate })}>
                {t("mdHeader.print")}
              </Button>
              <PrintDialog
                open={printRequest != null}
                onOpenChange={(o) => {
                  if (!o) closePrint();
                }}
                source={printRequest?.fileId != null ? { kind: "file", fileId: printRequest.fileId, format: "3mf" } : { kind: "model", modelId: model.id }}
                initialPlate={printRequest?.plate ?? null}
                initialAllPlates={printRequest?.allPlates ?? false}
                initialFileId={printRequest?.plate ? printRequest.fileId : null}
              />
            </>
          ) : null}
          {/* Queueing a model to print is a normal action too, not an edit. */}
          {can("printers:print") ? (
            <Button
              type="button"
              variant="outline"
              disabled={enqueueModel.isPending}
              onClick={() =>
                enqueueModel.mutate(model.id, {
                  onSuccess: () => toast.success(t("mdHeader.addedToQueue")),
                })
              }
            >
              <ListPlusIcon />
              {t("mdHeader.addToQueue")}
            </Button>
          ) : null}
          {canEdit && wide ? (
            <Button type="button" variant="outline" onClick={() => setRevisionOpen(true)}>
              <GitBranchPlusIcon />
              {t("mdRevisions.newRevision")}
            </Button>
          ) : null}
          {canEdit ? (
            <Button type="button" variant="outline" onClick={onToggleEditMode}>
              <PencilIcon />
              {editMode ? t("mdHeader.done") : t("mdHeader.editDetails")}
            </Button>
          ) : null}
          {/* Lifecycle actions (re-download, relocate, archive, delete) live
              behind this overflow menu regardless of edit mode -- edit mode
              only gates metadata (name/description/tags). Each item opens
              its existing dialog via controlled `open` state rather than a
              nested `DialogTrigger`, so the dialog survives the menu
              unmounting when it closes (standard Radix menu+dialog
              composition). */}
          <OverflowMenu
            variant="outline"
            size="icon"
            ariaLabel={t("mdHeader.moreActions")}
            groups={[
              {
                label: t("common.groupFile"),
                items: [
                  { id: "revision", label: t("mdRevisions.newRevision"), icon: GitBranchPlusIcon, hidden: !canEdit || wide, onSelect: () => setRevisionOpen(true) },
                  { id: "redownload", label: t("mdHeader.redownloadItem"), icon: DownloadIcon, disabled: !canRedownload, hidden: !canEdit, onSelect: () => setRedownloadOpen(true) },
                  /* Plain anchor -- the session cookie carries auth (R11-A). */
                  { id: "zip", label: t("mdHeader.downloadZip"), icon: FileArchiveIcon, href: `/api/models/${model.slug}/zip`, download: true },
                ],
              },
              {
                label: t("common.groupOrganize"),
                items: [
                  { id: "project", label: t("mdHeader.addToProject"), icon: FolderKanbanIcon, hidden: !can("library:write"), onSelect: () => setProjectOpen(true) },
                  { id: "relocate", label: t("mdHeader.moveCopy"), icon: FolderInputIcon, hidden: !canEdit, onSelect: onOpenRelocate },
                  { id: "archive", label: t("mdHeader.archiveItem"), icon: ArchiveIcon, hidden: !canEdit, onSelect: () => setArchiveOpen(true) },
                ],
              },
              {
                label: t("mdHeader.groupPage"),
                items: [{ id: "layout", label: t("layout.menu"), icon: LayoutPanelLeftIcon, hidden: !layoutItems, submenu: layoutItems }],
              },
              {
                label: t("common.groupDanger"),
                items: [{ id: "trash", label: t("mdHeader.trashItem"), icon: Trash2Icon, destructive: true, hidden: !canEdit, onSelect: () => setDeleteOpen(true) }],
              },
            ]}
          />
          <NewRevisionDialog model={model} open={revisionOpen} onOpenChange={setRevisionOpen} />
          <AddToProjectDialog open={projectOpen} onOpenChange={setProjectOpen} modelIds={[model.id]} />
          <RedownloadDialog model={model} open={redownloadOpen} onOpenChange={setRedownloadOpen} />
          <ConfirmDialog
            open={archiveOpen}
            onOpenChange={setArchiveOpen}
            title={t("mdHeader.archiveTitle", { name: model.name })}
            description={t("mdHeader.archiveDesc")}
            confirmLabel={t("mdHeader.archive")}
            destructive
            onConfirm={() => archiveModel.mutate(true)}
          />
          <ConfirmDialog
            open={deleteOpen}
            onOpenChange={setDeleteOpen}
            title={t("mdHeader.trashTitle")}
            description={t("mdHeader.trashDesc")}
            confirmLabel={t("mdHeader.trash")}
            destructive
            onConfirm={() =>
              deleteModel.mutate(undefined, {
                onSuccess: () => {
                  toast.success(t("mdHeader.movedToTrash"), {
                    action: {
                      label: t("mdHeader.undo"),
                      onClick: () =>
                        restoreTrash.mutate([model.id], {
                          onSuccess: () => toast.success(t("mdHeader.restored")),
                        }),
                    },
                  });
                  void navigate({ to: "/library" });
                },
              })
            }
          />
        </div>
      </div>
    </div>
  );
}

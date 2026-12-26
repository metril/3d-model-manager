/**
 * File explorer for a model's current revision, laid out as a split view that fills its panel:
 * a Finder/Drive-style sidebar (Folders, Kinds, Tags; collapsible to an icon rail) beside a
 * pinned toolbar + independently scrolling list of one-line rows. The whole panel is a drop
 * target for uploads (inline progress rows), single deletes are undoable, and a selection
 * turns the toolbar into a bulk bar.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  ArrowDownIcon,
  ArrowUpIcon,
  BoxesIcon,
  ChevronRightIcon,
  CombineIcon,
  FolderIcon,
  FolderInputIcon,
  FolderPlusIcon,
  LayersIcon,
  LayoutGridIcon,
  ListIcon,
  PlusIcon,
  SearchIcon,
  TagIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { modelQueryOptions } from "@/api/library";
import { useDeleteFiles } from "@/api/fileOps";
import { canAddToSession, isOrcaSlicerOpenable, useOrcaSlicerEnabled, useOrcaSlicerSession } from "@/api/orcaslicer";
import { useOrcaSlicerLauncher } from "@/components/orcaslicer/useOrcaSlicerLauncher";
import { useAuth } from "@/api/auth";
import { canEditModel } from "@/components/model-detail/permissions";
import { CombineDialog } from "@/components/model-detail/CombineDialog";
import { DocPreview } from "@/components/model-detail/explorer/DocPreview";
import { ExplorerContext, RevealContext, type ExplorerContextValue } from "@/components/model-detail/explorer/explorerContext";
import { DenseHeader } from "@/components/ui/dense-row";
import { EXPLORER_SLOTS, explorerHeaderColumns } from "@/components/model-detail/explorer/rowLayout";
import { FileEntry, FolderEntry, SELECT_CHECKBOX_CLASS } from "@/components/model-detail/explorer/FileEntry";
import { FileGroupEntry } from "@/components/model-detail/explorer/FileGroupEntry";
import { collapseGroupsToVariant, groupFiles, type FileGroup, type FileItem } from "@/components/model-detail/explorer/groupFiles";
import { isCombinable } from "@/components/model-detail/explorer/fileMeta";
import { useExplorerManage } from "@/components/model-detail/explorer/useExplorerManage";
import { FolderTree } from "@/components/model-detail/explorer/FolderTree";
import { UploadRow } from "@/components/model-detail/explorer/UploadRow";
import { checkState, fileKey, folderKey, useSelection } from "@/components/model-detail/explorer/selection";
import {
  TYPE_GROUPS,
  applyFilters,
  applySearch,
  baseName,
  dirName,
  breadcrumbs,
  buildTree,
  countByGroup,
  findNode,
  flattenFiles,
  sortFiles,
  type SortKey,
  type TreeNode,
  type TypeFilter,
  type TypeGroup,
} from "@/components/model-detail/explorer/tree";
import { pruneEmptyFolders, withEmptyFolders } from "@/components/model-detail/explorer/treeEdit";
import { useViewSettings } from "@/components/model-detail/explorer/viewSettings";
import { canArrange } from "@/components/plate/arrangeable";
import { PlateEditorDialog } from "@/components/plate/PlateEditorDialog";
import { EMPTY_TAG_FILTER, type TagFilterValue } from "@/components/tags/tagFilter";
import { Button } from "@/components/ui/button";
import { BulkBar } from "@/components/ui/bulk-bar";
import { Checkbox } from "@/components/ui/checkbox";
import { DropOverlay } from "@/components/ui/drop-overlay";
import { FilterSidebar, type SidebarSection } from "@/components/ui/filter-sidebar";
import { useSidebarPrefs } from "@/hooks/useSidebarPrefs";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { UploadTarget } from "@/components/upload/UploadDropzone";
import { useFileDrop } from "@/hooks/useFileDrop";
import { useUndoDelete } from "@/hooks/useUndoDelete";
import { useUploadQueue } from "@/hooks/useUploadQueue";
import { cn } from "@/lib/utils";
import type { FileOut, ModelDetail } from "@/api/types";

const SORT_KEYS: SortKey[] = ["name", "size", "mtime", "type"];
const ROOT_VALUE = "__root__";
const ALL_VALUE = "all";
/** A model with no folders and at most this many files gets only the Kinds section, collapsed. */
const SIMPLE_MAX_FILES = 8;
/** How long a finished upload row lingers before it hands over to the real file row. */
const STORED_LINGER_MS = 1500;

const KIND_MARKER: Record<TypeGroup, string> = {
  sliced: "bg-emerald-500",
  project: "bg-amber-500",
  mesh: "bg-sky-500",
  cad: "bg-violet-500",
  docs: "bg-slate-400",
  images: "bg-pink-500",
  misc: "bg-muted-foreground",
};

/** Folder paths (depth-first) with their nesting depth, for the narrow-layout folder picker. */
function flatFolders(node: TreeNode, depth = 0): { path: string; name: string; depth: number }[] {
  return node.folders.flatMap((child) => [{ path: child.path, name: child.name, depth }, ...flatFolders(child, depth + 1)]);
}

const REVEAL_MS = 2500;

const errMsg = (e: unknown, fallback: string) => (e instanceof ApiError ? e.detail : e instanceof Error && e.message ? e.message : fallback);

/** Keyed by model so folder/selection/client-only-folder state never leaks across models. */
export function FileExplorer(props: FileExplorerProps) {
  return <FileExplorerInner key={props.model.id} {...props} />;
}

interface FileExplorerProps {
  model: ModelDetail;
  /** Studio hand-off: jumps the viewer above to this file. Optional so the
   * explorer still renders standalone. */
  onViewIn3D?: (file: FileOut) => void;
  /** Fill the parent's height (a docked/popped-out panel) instead of the viewport-based height. */
  fill?: boolean;
}

function FileExplorerInner({ model, onViewIn3D, fill }: FileExplorerProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const auth = useAuth();
  // The upload API is owner-or-admin only (NULL-creator models: admin only).
  const canUpload = canEditModel(auth, model);

  // OrcaSlicer routes are admin-only (and need the sidecar configured): gate on the shared hook.
  const orcaEnabled = useOrcaSlicerEnabled();
  const orca = useOrcaSlicerLauncher(model.slug, orcaEnabled);
  const orcaSession = useOrcaSlicerSession({ enabled: orcaEnabled }).data;

  const [view, updateView] = useViewSettings();
  const selection = useSelection();
  const [folder, setFolder] = useState("");
  const [query, setQuery] = useState("");
  const [type, setType] = useState<TypeFilter>("all");
  const [tagId, setTagId] = useState<number | null>(null);
  const [previewId, setPreviewId] = useState<number | null>(null);
  const [showCombine, setShowCombine] = useState(false);
  const [arrangeFiles, setArrangeFiles] = useState<FileOut[] | null>(null);
  // Folders created in the UI exist only here until a file lands in them.
  const [extraFolders, setExtraFolders] = useState<string[]>([]);
  const tagFilter = useMemo<TagFilterValue>(() => (tagId === null ? EMPTY_TAG_FILTER : { tags: [tagId], mode: "any" }), [tagId]);

  // Single deletes hide the row at once and DELETE after the Undo window (flushed on unmount).
  const { mutateAsync: deleteAsync } = useDeleteFiles(model.slug);
  const undo = useUndoDelete<number>({
    commit: async (ids) => {
      const res = await deleteAsync(ids);
      if (res.failed > 0) throw res.firstError ?? new Error(t("explorer.manage.deleteFailed"));
    },
    undoLabel: t("explorer.undo"),
    onError: (e) => toast.error(errMsg(e, t("explorer.manage.deleteFailed"))),
  });
  const { hidden: hiddenIds, remove: undoRemove } = undo;
  const deleteFile = useCallback(
    (file: FileOut) => undoRemove([file.id], t("explorer.manage.deletedFile", { name: baseName(file.rel_path) })),
    [undoRemove, t],
  );

  const currentRevision = model.current_revision;
  const allFiles = useMemo(() => (currentRevision?.files ?? []).filter((file) => !hiddenIds.has(file.id)), [currentRevision, hiddenIds]);
  const realTree = useMemo(() => buildTree(allFiles), [allFiles]);
  const fullTree = useMemo(() => withEmptyFolders(buildTree(allFiles), extraFolders), [allFiles, extraFolders]);
  const prunedFolders = pruneEmptyFolders(realTree, extraFolders);
  if (prunedFolders.length !== extraFolders.length) setExtraFolders(prunedFolders);
  // A folder that vanished (file deleted/moved) falls back to the root.
  const current = findNode(fullTree, folder) ? folder : "";
  const scope = findNode(fullTree, current) ?? fullTree;

  // A search or a specific kind/tag lists matches flat across the whole subtree;
  // plain "All" keeps the folder view (subfolders + direct files).
  const flat = query.trim() !== "" || type !== "all";
  const scopeFiles = useMemo(() => flattenFiles(scope), [scope]);
  // Kind counts always cover the subtree, i.e. what clicking the kind lists.
  const counts = useMemo(() => countByGroup(applySearch(scopeFiles, { query, tagFilter })), [scopeFiles, query, tagFilter]);
  const matched = useMemo(() => applyFilters(scopeFiles, { query, tagFilter, type }), [scopeFiles, query, tagFilter, type]);

  // Search results are flat across the subtree; otherwise show this folder's
  // direct subfolders and files (only those that still contain a match).
  const plainView = !flat && tagFilter.tags.length === 0;
  const shownTree = useMemo(
    () => findNode(plainView ? withEmptyFolders(buildTree(matched), extraFolders) : buildTree(matched), current),
    [matched, current, plainView, extraFolders],
  );
  const shownFiles = useMemo(
    () => sortFiles(flat ? matched : (shownTree?.files ?? []), view.sort, view.dir),
    [flat, matched, shownTree, view.sort, view.dir],
  );
  const shownFolders = useMemo(() => {
    if (flat) return [];
    const folders = [...(shownTree?.folders ?? [])];
    return view.sort === "name" && view.dir === "desc" ? folders.reverse() : folders;
  }, [flat, shownTree, view.sort, view.dir]);

  const items = useMemo<FileItem[]>(
    () => (view.grouping === "grouped" ? groupFiles(shownFiles) : shownFiles.map((file) => ({ type: "file", file }))),
    [view.grouping, shownFiles],
  );
  const groups = useMemo(() => items.flatMap((item): FileGroup[] => (item.type === "group" ? [item.group] : [])), [items]);
  const visibleKeys = useMemo(
    () => [...shownFolders.map((node) => folderKey(node.path)), ...shownFiles.map((file) => fileKey(file.id))],
    [shownFolders, shownFiles],
  );

  const previewFile = previewId === null ? null : (allFiles.find((file) => file.id === previewId) ?? null);
  // Bulk actions only ever touch files that are currently visible.
  const selectedCount = selection.keys.size;
  const selectedFiles = useMemo(
    () => shownFiles.filter((file) => selection.has(fileKey(file.id)) && isCombinable(file)),
    [shownFiles, selection],
  );

  // A fully selected group contributes ONE OrcaSlicer variant (3MF project, else mesh/CAD).
  const orcaOpenable = useMemo(() => {
    const selected = shownFiles.filter((file) => selection.has(fileKey(file.id)));
    const candidates = selected.filter((file) => !!file.verified_at && isOrcaSlicerOpenable(file));
    return collapseGroupsToVariant(candidates, new Set(selected.map((file) => file.id)), groups);
  }, [shownFiles, selection, groups]);
  const orcaAddable = useMemo(
    () => orcaOpenable.filter((file) => canAddToSession(orcaSession, model.slug, file.id)),
    [orcaOpenable, orcaSession, model.slug],
  );

  // Selection never outlives visibility: drop ids hidden by a new folder, search, kind or tag.
  const { retain, clear: clearSelection, toggle: toggleKey, toggleMany } = selection;
  useEffect(() => {
    retain(new Set([...shownFiles.map((file) => fileKey(file.id)), ...shownFolders.map((node) => folderKey(node.path))]));
  }, [shownFiles, shownFolders, retain]);

  const previewRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (previewId === null) return;
    const el = previewRef.current;
    el?.scrollIntoView?.({ block: "nearest" });
    el?.focus({ preventScroll: true });
  }, [previewId]);

  const navigate = useCallback(
    (path: string) => {
      setFolder(path);
      setQuery("");
      clearSelection();
    },
    [clearSelection],
  );
  const toggleFolderSelected = useCallback((path: string, on: boolean) => toggleKey(folderKey(path), on), [toggleKey]);
  const toggleSelected = useCallback((file: FileOut, on: boolean) => toggleKey(fileKey(file.id), on), [toggleKey]);
  const toggleGroupSelected = useCallback((files: FileOut[], on: boolean) => toggleMany(files.map((file) => fileKey(file.id)), on), [toggleMany]);
  const togglePreview = useCallback((file: FileOut) => setPreviewId((prev) => (prev === file.id ? null : file.id)), []);
  const arrangeOne = useCallback((file: FileOut) => setArrangeFiles([file]), []);

  // Uploads always target the model's CURRENT revision through the existing
  // `PUT /api/uploads` seam -- never `create_revision` (a costly full
  // snapshot-copy that 409s mid-upload).
  const resolveTarget = useCallback(async (): Promise<UploadTarget | null> => {
    if (!currentRevision) return null;
    return { modelId: model.id, revisionId: currentRevision.id };
  }, [currentRevision, model.id]);
  const handleUploadComplete = useCallback(() => {
    // The gallery-only `["models"]` key wouldn't refresh THIS already-open
    // detail page -- invalidate the specific model-detail query instead.
    void queryClient.invalidateQueries({ queryKey: modelQueryOptions(model.slug).queryKey });
    void queryClient.invalidateQueries({ queryKey: ["storage"] });
  }, [queryClient, model.slug]);
  const uploads = useUploadQueue({ resolveTarget, onUploadComplete: handleUploadComplete, relPathPrefix: current, autoStart: true });
  const { addFiles, addPicked, removeItem } = uploads;

  // A finished upload row lingers briefly, then hands over to the real file row.
  const storedIds = uploads.queue.filter((item) => item.status === "stored").map((item) => item.id).join(",");
  useEffect(() => {
    const ids = storedIds ? storedIds.split(",") : [];
    const timers = ids.map((id) => setTimeout(() => removeItem(id), STORED_LINGER_MS));
    return () => timers.forEach(clearTimeout);
  }, [storedIds, removeItem]);

  const { dragging, dropProps: panelDrop } = useFileDrop({ onFiles: (files) => addFiles(files), disabled: !canUpload || !currentRevision });
  const pickRef = useRef<HTMLInputElement>(null);
  const pickPrefix = useRef<string | null>(null);
  const pickFiles = useCallback((prefix: string | null) => {
    pickPrefix.current = prefix;
    pickRef.current?.click();
  }, []);
  const uploadHere = useCallback((path: string) => pickFiles(path), [pickFiles]);
  const dropIntoFolder = useCallback((path: string, files: Parameters<typeof addFiles>[0]) => addFiles(files, path), [addFiles]);

  // "Reveal" from a details drawer: show the file's folder unfiltered, open its group, flash its row.
  const [reveal, setReveal] = useState<{ id: number } | null>(null);
  const revealFile = useCallback(
    (fileId: number) => {
      const file = allFiles.find((f) => f.id === fileId);
      if (!file) return;
      navigate(dirName(file.rel_path));
      setType("all");
      setTagId(null);
      setReveal({ id: fileId });
    },
    [allFiles, navigate],
  );
  useEffect(() => {
    if (!reveal) return;
    const timer = setTimeout(() => setReveal(null), REVEAL_MS);
    return () => clearTimeout(timer);
  }, [reveal]);
  const ctx = useMemo<ExplorerContextValue>(
    () => ({ model, canUpload, currentFolder: current, setCurrentFolder: navigate, selection, files: allFiles, revealFile }),
    [model, canUpload, current, navigate, selection, allFiles, revealFile],
  );
  const manage = useExplorerManage({
    model,
    canUpload,
    allFiles,
    tree: fullTree,
    extraFolders,
    setExtraFolders,
    currentFolder: current,
    setCurrentFolder: navigate,
    selection,
    onUploadHere: uploadHere,
    onFilesDrop: dropIntoFolder,
  });
  const { onDragStartFile, folderActions: manageFolderActions, folderGroups, openNewFolder } = manage;
  const trail = breadcrumbs(current);
  const newFolderEmpty = extraFolders.includes(current) && scope.total === 0;
  const rootLabel = t("explorer.root");
  const rev = currentRevision?.number;

  // ---- sidebar ----
  const simple = fullTree.folders.length === 0 && allFiles.length <= SIMPLE_MAX_FILES;
  const sidebarPrefs = useSidebarPrefs(`tdmm.fileExplorer.sidebar.${auth.data?.id ?? "anon"}`, simple);
  const tagCounts = useMemo(() => {
    const byId = new Map<number, { id: number; name: string; count: number }>();
    for (const file of allFiles) {
      for (const tag of file.tag_refs ?? []) {
        const entry = byId.get(tag.id) ?? { id: tag.id, name: tag.name, count: 0 };
        entry.count += 1;
        byId.set(tag.id, entry);
      }
    }
    return [...byId.values()].sort((a, b) => a.name.localeCompare(b.name));
  }, [allFiles]);
  const sections: SidebarSection[] = [
    {
      id: "folders",
      label: t("explorer.folders"),
      icon: FolderIcon,
      hidden: simple,
      action: canUpload ? { label: t("explorer.manage.newFolder"), icon: FolderPlusIcon, onClick: openNewFolder } : undefined,
      children: (
        <FolderTree
          root={fullTree}
          current={current}
          onSelect={navigate}
          rootLabel={rootLabel}
          folderSlot={manageFolderActions}
          folderMenu={folderGroups}
          dropProps={manage.dropProps}
        />
      ),
    },
    {
      id: "kinds",
      label: t("explorer.kinds"),
      icon: LayersIcon,
      items: [
        { id: "all", label: t("explorer.type.all"), count: counts.all, active: type === "all", onSelect: () => setType("all") },
        ...TYPE_GROUPS.filter((key) => counts[key] > 0 || type === key).map((key) => ({
          id: key,
          label: t(`explorer.type.${key}`),
          count: counts[key],
          marker: <span aria-hidden className={cn("size-2 shrink-0 rounded-[3px]", KIND_MARKER[key])} />,
          active: type === key,
          onSelect: () => setType(type === key ? "all" : key),
        })),
      ],
    },
    {
      id: "tags",
      label: t("explorer.tags"),
      icon: TagIcon,
      hidden: tagCounts.length === 0,
      items: tagCounts.map((tag) => ({
        id: String(tag.id),
        label: tag.name,
        count: tag.count,
        marker: <span className="text-muted-foreground">#</span>,
        active: tagId === tag.id,
        onSelect: () => setTagId(tagId === tag.id ? null : tag.id),
      })),
    },
  ];

  const filtersActive = query !== "" || type !== "all" || tagId !== null;
  const activeTag = tagCounts.find((tag) => tag.id === tagId);
  const folderOptions = flatFolders(fullTree);

  const toolbar =
    selectedCount > 0 && canUpload ? (
      <BulkBar count={selectedCount} countLabel={t("explorer.selected", { count: selectedCount })} clearLabel={t("explorer.clear")} onClear={clearSelection}>
        {selectedFiles.length > 0 ? (
          <Button type="button" size="sm" onClick={() => setShowCombine(true)}>
            <CombineIcon className="size-4" />
            {t("explorer.combine")}
          </Button>
        ) : null}
        {selectedFiles.some(canArrange) ? (
          <Button type="button" size="sm" variant="outline" onClick={() => setArrangeFiles(selectedFiles.filter(canArrange))}>
            <LayoutGridIcon className="size-4" />
            {t("explorer.arrange")}
          </Button>
        ) : null}
        {orcaEnabled && orcaOpenable.length > 0 ? (
          <Button type="button" size="sm" variant="outline" onClick={() => orca.launch(orcaOpenable)}>
            <BoxesIcon className="size-4" />
            {t("orcaslicer.openSelected")}
          </Button>
        ) : null}
        {orcaEnabled && orcaAddable.length > 0 ? (
          <Button type="button" size="sm" variant="outline" onClick={() => orca.add(orcaAddable)}>
            <BoxesIcon className="size-4" />
            {t("orcaslicer.addSelected")}
          </Button>
        ) : null}
        <Button type="button" size="sm" variant="outline" disabled={manage.busy} onClick={manage.selectionMove}>
          <FolderInputIcon className="size-4" />
          {t("explorer.manage.move")}
        </Button>
        <Button type="button" size="sm" variant="outline" disabled={manage.busy} onClick={manage.selectionDelete}>
          <Trash2Icon className="size-4" />
          {t("explorer.manage.delete")}
        </Button>
      </BulkBar>
    ) : (
      <div className="flex min-h-12 flex-wrap items-center gap-x-2 gap-y-1 border-b px-3 py-1.5">
        <nav aria-label={t("explorer.path")} className="flex min-w-0 flex-auto flex-wrap items-center gap-1 text-sm">
          {trail.map((crumb, index) => (
            <span key={crumb.path} className="flex min-w-0 max-w-full items-center gap-1">
              {index > 0 ? <ChevronRightIcon className="size-3.5 text-muted-foreground" /> : null}
              <button
                type="button"
                {...manage.dropProps(crumb.path)}
                onClick={() => navigate(crumb.path)}
                aria-current={index === trail.length - 1 ? "page" : undefined}
                title={crumb.name || rootLabel}
                className="max-w-full truncate rounded px-1.5 py-0.5 text-muted-foreground hover:bg-muted hover:text-foreground aria-current:font-medium aria-current:text-foreground data-[drop-over=true]:bg-primary/15 data-[drop-over=true]:ring-1 data-[drop-over=true]:ring-primary/50"
              >
                {crumb.name || rootLabel}
              </button>
            </span>
          ))}
          {type !== "all" ? <FilterPill label={t(`explorer.type.${type}`)} clearLabel={t("explorer.clearFilter")} onClear={() => setType("all")} /> : null}
          {activeTag ? <FilterPill label={`#${activeTag.name}`} clearLabel={t("explorer.clearFilter")} onClear={() => setTagId(null)} /> : null}
        </nav>
        {/* Narrow panels hide the sidebar: folder + kind pickers take its place. */}
        <div className="flex items-center gap-1 @2xl/explorer:hidden">
          {folderOptions.length > 0 ? (
            <Select value={current === "" ? ROOT_VALUE : current} onValueChange={(value) => navigate(value === ROOT_VALUE ? "" : value)}>
              <SelectTrigger size="sm" aria-label={t("explorer.folders")} className="w-32">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ROOT_VALUE}>{rootLabel}</SelectItem>
                {folderOptions.map((option) => (
                  <SelectItem key={option.path} value={option.path}>
                    {`${" ".repeat(option.depth)}${option.name}`}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : null}
          <Select value={type} onValueChange={(value) => setType(value as TypeFilter)}>
            <SelectTrigger size="sm" aria-label={t("explorer.kinds")} className="w-28">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL_VALUE}>{t("explorer.type.all")}</SelectItem>
              {TYPE_GROUPS.filter((key) => counts[key] > 0).map((key) => (
                <SelectItem key={key} value={key}>
                  {`${t(`explorer.type.${key}`)} (${counts[key]})`}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="relative w-44 min-w-32">
          <SearchIcon className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input value={query} onChange={(event) => setQuery(event.target.value)} placeholder={t("explorer.search")} aria-label={t("explorer.search")} className="h-8 pl-8" />
        </div>
        <Select value={view.sort} onValueChange={(value) => updateView({ sort: value as SortKey })}>
          <SelectTrigger size="sm" aria-label={t("explorer.sortBy")} className="w-24">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {SORT_KEYS.map((key) => (
              <SelectItem key={key} value={key}>
                {t(`explorer.sort.${key}`)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button
          type="button"
          size="icon-sm"
          variant="ghost"
          aria-label={t(view.dir === "asc" ? "explorer.ascending" : "explorer.descending")}
          onClick={() => updateView({ dir: view.dir === "asc" ? "desc" : "asc" })}
        >
          {view.dir === "asc" ? <ArrowUpIcon className="size-4" /> : <ArrowDownIcon className="size-4" />}
        </Button>
        <div role="group" aria-label={t("explorer.layout")} className="flex gap-0.5">
          <Button type="button" size="icon-sm" variant={view.layout === "list" ? "secondary" : "ghost"} aria-label={t("explorer.listView")} aria-pressed={view.layout === "list"} onClick={() => updateView({ layout: "list" })}>
            <ListIcon className="size-4" />
          </Button>
          <Button type="button" size="icon-sm" variant={view.layout === "grid" ? "secondary" : "ghost"} aria-label={t("explorer.gridView")} aria-pressed={view.layout === "grid"} onClick={() => updateView({ layout: "grid" })}>
            <LayoutGridIcon className="size-4" />
          </Button>
        </div>
        <div role="group" aria-label={t("explorer.grouping")} className="flex gap-0.5">
          {(["grouped", "flat"] as const).map((mode) => (
            <Button key={mode} type="button" size="sm" variant={view.grouping === mode ? "secondary" : "ghost"} aria-pressed={view.grouping === mode} onClick={() => updateView({ grouping: mode })}>
              {t(mode === "grouped" ? "explorer.grouped" : "explorer.ungrouped")}
            </Button>
          ))}
        </div>
        {canUpload && simple ? (
          <Button type="button" size="icon-sm" variant="ghost" aria-label={t("explorer.manage.newFolder")} title={t("explorer.manage.newFolder")} onClick={openNewFolder}>
            <FolderPlusIcon className="size-4" />
          </Button>
        ) : null}
        {canUpload && currentRevision ? (
          <Button type="button" size="sm" onClick={() => pickFiles(null)}>
            <PlusIcon className="size-4" />
            {t("explorer.addFiles")}
          </Button>
        ) : null}
      </div>
    );

  const empty = shownFiles.length === 0 && shownFolders.length === 0 && uploads.queue.length === 0;

  return (
    <ExplorerContext.Provider value={ctx}>
    <RevealContext.Provider value={reveal}>
      <div
        {...panelDrop}
        className={cn(
          "@container/explorer relative flex min-h-0 overflow-hidden rounded-lg border bg-card/40",
          fill ? "h-full" : "h-[clamp(26rem,calc(100dvh-11rem),64rem)]",
        )}
        data-testid="file-explorer"
      >
        {currentRevision && allFiles.length > 0 ? (
          <div className="hidden min-h-0 @2xl/explorer:flex">
            <FilterSidebar
              sections={sections}
              prefs={sidebarPrefs}
              ariaLabel={t("explorer.browse")}
              collapseLabel={t("explorer.collapseSidebar")}
              expandLabel={t("explorer.expandSidebar")}
              resizeLabel={t("explorer.resizeSidebar")}
            />
          </div>
        ) : null}

        <div className="relative flex min-w-0 flex-1 flex-col">
          {currentRevision ? toolbar : null}

          {manage.busy ? (
            <p role="status" className="border-b px-3 py-1 text-sm text-muted-foreground">
              {t("explorer.busy")}
            </p>
          ) : null}

          <div className="min-h-0 flex-1 overflow-y-auto" data-testid="file-list-scroll">
            {allFiles.length === 0 && uploads.queue.length === 0 ? (
              <div className="space-y-1 py-10 text-center text-sm text-muted-foreground">
                <p>{t("explorer.noFiles")}</p>
                {canUpload ? <p>{t("explorer.dropHintEmpty")}</p> : null}
              </div>
            ) : (
              <div className={view.layout === "list" ? "@container/files" : undefined}>
                {canUpload && (shownFiles.length > 0 || shownFolders.length > 0) ? (
                  view.layout === "list" ? (
                    <DenseHeader
                      className="sticky top-0 z-10 h-8 bg-card"
                      expander
                      leading={
                        <Checkbox
                          checked={checkState(selection.keys, visibleKeys)}
                          className={SELECT_CHECKBOX_CLASS}
                          onCheckedChange={(v) => toggleMany(visibleKeys, v === true)}
                          aria-label={t("explorer.selectAll")}
                        />
                      }
                      thumb
                      nameLabel={t("explorer.nameHeader")}
                      columns={explorerHeaderColumns(t("explorer.sort.size"), t("explorer.sort.mtime"))}
                      {...EXPLORER_SLOTS}
                      kebab
                    />
                  ) : (
                  <div className="sticky top-0 z-10 flex h-8 items-center gap-2 border-b bg-card px-2 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
                    <span className="w-6 shrink-0" />
                    <span className="flex w-5 shrink-0 items-center justify-center">
                      <Checkbox
                        checked={checkState(selection.keys, visibleKeys)}
                        className={SELECT_CHECKBOX_CLASS}
                        onCheckedChange={(v) => toggleMany(visibleKeys, v === true)}
                        aria-label={t("explorer.selectAll")}
                      />
                    </span>
                    <span>{t("explorer.nameHeader")}</span>
                  </div>
                  )
                ) : null}

                {empty ? (
                  <p className="py-10 text-center text-sm text-muted-foreground">
                    {filtersActive ? t("explorer.noMatch") : newFolderEmpty ? t("explorer.emptyNewFolder") : t("explorer.emptyFolder")}
                  </p>
                ) : (
                  <ul
                    role="list"
                    className={cn(view.layout === "grid" ? "grid grid-cols-[repeat(auto-fill,minmax(15rem,1fr))] gap-3 p-3" : undefined)}
                  >
                    {uploads.queue.map((item) => (
                      <UploadRow
                        key={item.id}
                        item={item}
                        onCancel={() => uploads.cancelItem(item)}
                        onRetry={() => uploads.retry(item)}
                        onRemove={() => uploads.removeItem(item.id)}
                        onUploadAnyway={() => uploads.uploadAnyway(item)}
                      />
                    ))}
                    {shownFolders.map((node) => (
                      <FolderEntry
                        key={node.path}
                        node={node}
                        layout={view.layout}
                        onOpen={navigate}
                        actionsSlot={manageFolderActions(node.path)}
                        selectable={canUpload}
                        selected={selection.has(folderKey(node.path))}
                        onSelectedChange={toggleFolderSelected}
                        onDragStartFolder={canUpload ? manage.onDragStartFolder : undefined}
                        dropProps={manage.dropProps}
                      />
                    ))}
                    {items.map((item) => {
                      const entryProps = {
                        model,
                        layout: view.layout,
                        selectable: canUpload,
                        onTogglePreview: togglePreview,
                        onViewIn3D,
                        onArrange: canUpload ? arrangeOne : undefined,
                        onDelete: canUpload ? deleteFile : undefined,
                        organizeItems: manage.fileItems,
                        onDragStartFile: canUpload ? onDragStartFile : undefined,
                      };
                      const labelOf = (file: FileOut) => (flat ? file.rel_path : baseName(file.rel_path));
                      if (item.type === "group") {
                        const { group } = item;
                        return (
                          <FileGroupEntry
                            key={group.key}
                            {...entryProps}
                            group={group}
                            groupLabel={flat && group.folder ? `${group.folder}/${group.stem}` : group.stem}
                            childLabel={labelOf}
                            selectedKeys={selection.keys}
                            onSelectedChange={toggleSelected}
                            onGroupSelectedChange={toggleGroupSelected}
                          />
                        );
                      }
                      const { file } = item;
                      return <FileEntry key={file.id} {...entryProps} file={file} label={labelOf(file)} selected={selection.has(fileKey(file.id))} onSelectedChange={toggleSelected} />;
                    })}
                  </ul>
                )}
              </div>
            )}

            {previewFile ? (
              <section
                ref={previewRef}
                tabIndex={-1}
                aria-label={t("explorer.previewTitle", { name: baseName(previewFile.rel_path) })}
                className="m-3 rounded-lg border bg-card p-3 outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <div className="mb-2 flex items-center justify-between gap-2">
                  <p className="min-w-0 truncate font-mono text-xs" title={previewFile.rel_path}>
                    {previewFile.rel_path}
                  </p>
                  <Button type="button" size="icon-sm" variant="ghost" aria-label={t("explorer.closePreview")} onClick={() => setPreviewId(null)}>
                    <XIcon className="size-4" />
                  </Button>
                </div>
                <div data-testid={`doc-preview-${previewFile.id}`} className="[overflow-wrap:anywhere]">
                  <DocPreview file={previewFile} />
                </div>
              </section>
            ) : null}
          </div>
        </div>

        <DropOverlay
          active={dragging}
          title={t("explorer.dropTitle", { rev: rev ?? "" })}
          hint={t("explorer.dropHint", { path: current === "" ? rootLabel : current })}
        />
        <input
          ref={pickRef}
          type="file"
          multiple
          hidden
          aria-label={t("explorer.addFiles")}
          data-testid="explorer-file-input"
          onChange={(event) => {
            addPicked(event.target.files, pickPrefix.current ?? undefined);
            event.target.value = "";
          }}
        />

        {manage.dialogs}
        {orca.dialog}

        {arrangeFiles ? (
          <PlateEditorDialog
            open
            onOpenChange={(open) => {
              if (!open) {
                setArrangeFiles(null);
                selection.clear();
              }
            }}
            slug={model.slug}
            files={arrangeFiles}
          />
        ) : null}

        {showCombine ? (
          <CombineDialog
            open
            onOpenChange={(open) => {
              setShowCombine(open);
              if (!open) selection.clear();
            }}
            slug={model.slug}
            files={selectedFiles}
          />
        ) : null}
      </div>
    </RevealContext.Provider>
    </ExplorerContext.Provider>
  );
}

function FilterPill({ label, clearLabel, onClear }: { label: string; clearLabel: string; onClear: () => void }) {
  return (
    <span className="ml-1 inline-flex items-center gap-0.5 rounded-full bg-muted py-0.5 pr-0.5 pl-2 text-xs">
      {label}
      <Button type="button" size="icon-xs" variant="ghost" className="size-4 rounded-full" aria-label={`${clearLabel}: ${label}`} onClick={onClear}>
        <XIcon className="size-3" />
      </Button>
    </span>
  );
}

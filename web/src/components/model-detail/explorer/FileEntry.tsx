import { memo, useContext, useEffect, useRef, useState, type DragEvent, type HTMLAttributes, type KeyboardEvent, type MouseEvent, type ReactNode } from "react";
import { ChevronRightIcon, DownloadIcon, FolderIcon, Trash2Icon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { RevealContext } from "@/components/model-detail/explorer/explorerContext";
import { DesignSourceChip, RowSourceChip } from "@/components/model-detail/explorer/DesignSourceChip";
import { FileDetails } from "@/components/model-detail/explorer/FileDetails";
import { FileThumb } from "@/components/model-detail/explorer/FileThumb";
import { fileStat } from "@/components/model-detail/explorer/fileMeta";
import { useFileRowActions } from "@/components/model-detail/explorer/useFileRowActions";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { EXPLORER_SLOTS, explorerColumns } from "./rowLayout";
import { DenseRow } from "@/components/ui/dense-row";
import { FormatChip } from "@/components/ui/format-chip";
import { AiSlicedChip } from "@/components/model-detail/explorer/AiSlicedChip";
import { OverflowMenu, type OverflowItem } from "@/components/ui/overflow-menu";
import { SplitButton } from "@/components/ui/split-button";
import { EMPTY_VALUE, formatDate, humanizeBytes } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { FileOut, ModelDetail } from "@/api/types";
import type { TreeNode } from "@/components/model-detail/explorer/tree";
import { MiddleTruncate } from "@/components/ui/middle-truncate";

/** Selection checkbox: 18px with a >=3:1 unchecked border (the default `border-input` is too faint). */
export const SELECT_CHECKBOX_CLASS = "size-[18px] border-[#7B8BA1] dark:border-[#8696AB] [&>span>svg]:size-3.5";

/** A just-revealed row (jumped to from a details drawer). */
export const REVEAL_CLASS = "ring-2 ring-primary/70 ring-inset bg-primary/10";

export type EntryLayout = "list" | "grid";

export interface FileEntryProps {
  file: FileOut;
  model: ModelDetail;
  layout: EntryLayout;
  /** Name shown on the row (the base name inside a folder, the full path in search results). */
  label: string;
  /** Renders a selection checkbox when set. */
  selectable?: boolean;
  selected?: boolean;
  /** Callbacks take the file so the parent can pass one stable function to every row. */
  onSelectedChange?: (file: FileOut, on: boolean) => void;
  /** The Preview primary action for docs toggles the explorer's side preview. */
  onTogglePreview?: (file: FileOut) => void;
  onViewIn3D?: (file: FileOut) => void;
  onArrange?: (file: FileOut) => void;
  /** Organize-group items (rename, move) merged into the row's single overflow menu. */
  organizeItems?: (file: FileOut) => OverflowItem[];
  /** Deletes the file with an Undo toast (trash icon, menu item and the Delete key). */
  onDelete?: (file: FileOut) => void;
  /** Rendered as a child of an expanded group. */
  nested?: boolean;
  /** Starts a drag-to-move of this file; makes the row draggable when set. */
  onDragStartFile?: (event: DragEvent, file: FileOut) => void;
}

/** True when the click/key came from an interactive child (button, link, checkbox, menu). */
const fromControl = (target: EventTarget) =>
  target instanceof Element && !!target.closest("button, a, input, textarea, select, [role='checkbox'], [role='menuitem']");

export const FileEntry = memo(function FileEntry(props: FileEntryProps) {
  const { file, model, layout, label, selectable, selected, nested, onSelectedChange, onDragStartFile, onDelete, onTogglePreview } = props;
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const reveal = useContext(RevealContext);
  const revealed = reveal?.id === file.id;
  const rowRef = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (revealed) rowRef.current?.scrollIntoView?.({ block: "center" });
  }, [revealed, reveal]);
  const { primary, splitGroups, kebabGroups, dialogs } = useFileRowActions({
    file,
    model,
    onViewIn3D: props.onViewIn3D,
    onArrange: props.onArrange,
    organizeItems: props.organizeItems,
    onDelete,
    onPreview: onTogglePreview,
  });

  const checkbox =
    selectable && onSelectedChange ? (
      <Checkbox
        checked={selected === true}
        className={SELECT_CHECKBOX_CLASS}
        onCheckedChange={(v) => onSelectedChange(file, v === true)}
        aria-label={t("explorer.select", { path: file.rel_path })}
      />
    ) : null;
  const stat = fileStat(file);
  const sourceLabel = file.design_source_label;
  const aiChip = <AiSlicedChip files={[file]} />;
  const name = <MiddleTruncate text={label} title={file.rel_path} />;
  const split = (
    <SplitButton
      fill={layout !== "grid"}
      primaryLabel={primary?.label}
      primaryIcon={primary?.icon}
      primaryAriaLabel={primary?.ariaLabel}
      onPrimary={primary?.onClick}
      groups={splitGroups}
      menuAriaLabel={t("explorer.moreWaysToOpen", { path: file.rel_path })}
    />
  );
  const kebab = <OverflowMenu ariaLabel={t("common.moreActionsFor", { name: file.rel_path })} groups={kebabGroups} />;
  const dragProps: HTMLAttributes<HTMLLIElement> = onDragStartFile
    ? { draggable: true, onDragStart: (event) => onDragStartFile(event, file) }
    : {};

  if (layout === "grid") {
    return (
      <li
        {...dragProps}
        ref={rowRef}
        className={cn("@container/files flex min-w-0 flex-col gap-2 rounded-lg border bg-card p-3", selected && "border-primary/60 bg-primary/5", revealed && REVEAL_CLASS)}
      >
        <div className="flex items-start gap-2">
          {checkbox}
          <FileThumb file={file} className="size-16 shrink-0" />
          <div className="min-w-0 flex-1">
            <MiddleTruncate text={label} title={file.rel_path} className="font-mono text-xs" />
            {sourceLabel ? <DesignSourceChip label={sourceLabel} className="mt-1" /> : null}
            <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground">
              <FormatChip file={file} />
              {aiChip}
              <span className="truncate">{[stat, humanizeBytes(file.size)].filter(Boolean).join(" · ")}</span>
            </div>
          </div>
        </div>
        <div className="flex items-center justify-end gap-1">
          {split}
          {kebab}
        </div>
        {dialogs}
      </li>
    );
  }

  const rowClick = (event: MouseEvent<HTMLLIElement>) => {
    if (!fromControl(event.target)) setOpen((prev) => !prev);
  };
  const rowKeyDown = (event: KeyboardEvent<HTMLLIElement>) => {
    if (event.key === "Delete" && onDelete && !(event.target instanceof HTMLInputElement) && !(event.target instanceof HTMLTextAreaElement)) {
      event.preventDefault();
      onDelete(file);
    }
  };

  return (
    <DenseRow
      liRef={rowRef}
      liProps={{ ...dragProps, onClick: rowClick, onKeyDown: rowKeyDown, className: revealed ? REVEAL_CLASS : undefined }}
      selected={selected}
      nested={nested}
      expander={
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          aria-expanded={open}
          aria-label={t(open ? "explorer.hideDetails" : "explorer.showDetails", { path: file.rel_path })}
          onClick={() => setOpen((prev) => !prev)}
        >
          <ChevronRightIcon className={cn("size-3.5 transition-transform", open && "rotate-90")} />
        </Button>
      }
      leading={checkbox}
      thumb={<FileThumb file={file} className="size-8" />}
      name={
        sourceLabel ? (
          <span className="flex min-w-0 items-center gap-2">
            <span className="min-w-0">{name}</span>
            <RowSourceChip label={sourceLabel} placement="beside" />
          </span>
        ) : (
          name
        )
      }
      nameTitle={file.rel_path}
      meta={
        <>
          <FormatChip file={file} />
          {aiChip}
          {stat ? <span className="truncate" title={stat}>{stat}</span> : null}
        </>
      }
      columns={explorerColumns(humanizeBytes(file.size), formatDate(file.mtime))}
      {...EXPLORER_SLOTS}
      hoverActions={
        <>
          {file.verified_at ? (
            <Button type="button" size="icon-sm" variant="ghost" asChild>
              <a href={`/api/files/${file.id}/download`} aria-label={t("mdFileActions.downloadAria", { path: file.rel_path })} title={t("mdFileActions.download")}>
                <DownloadIcon className="size-4" />
              </a>
            </Button>
          ) : null}
          {onDelete ? (
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              aria-label={t("mdFileActions.deleteAria", { path: file.rel_path })}
              title={t("common.delete")}
              onClick={() => onDelete(file)}
            >
              <Trash2Icon className="size-4" />
            </Button>
          ) : null}
        </>
      }
      trailing={split}
      kebab={
        <>
          {kebab}
          {dialogs}
        </>
      }
      below={
        sourceLabel || open ? (
          <>
            {sourceLabel ? <RowSourceChip label={sourceLabel} placement="under" /> : null}
            {open ? <FileDetails file={file} model={model} /> : null}
          </>
        ) : undefined
      }
    />
  );
});

/** A subfolder entry in the current folder; it can be selected, dragged, and dropped onto.
 * `actionsSlot` holds the folder's menu. */
export function FolderEntry({
  node,
  layout,
  onOpen,
  actionsSlot,
  selectable,
  selected,
  onSelectedChange,
  onDragStartFolder,
  dropProps,
}: {
  node: TreeNode;
  layout: EntryLayout;
  onOpen: (path: string) => void;
  actionsSlot?: ReactNode;
  selectable?: boolean;
  selected?: boolean;
  onSelectedChange?: (path: string, on: boolean) => void;
  onDragStartFolder?: (event: DragEvent, path: string) => void;
  dropProps?: (path: string) => HTMLAttributes<HTMLElement>;
}) {
  const { t } = useTranslation();
  const count = t("explorer.fileCount", { count: node.total });
  const checkbox =
    selectable && onSelectedChange ? (
      <Checkbox
        checked={selected === true}
        className={SELECT_CHECKBOX_CLASS}
        onCheckedChange={(v) => onSelectedChange(node.path, v === true)}
        aria-label={t("explorer.selectFolder", { path: node.path })}
      />
    ) : null;
  const liProps = {
    ...(dropProps?.(node.path) as HTMLAttributes<HTMLLIElement> | undefined),
    ...(onDragStartFolder ? { draggable: true, onDragStart: (event: DragEvent) => onDragStartFolder(event, node.path) } : {}),
  };
  if (layout === "grid") {
    return (
      <li
        {...liProps}
        className={cn(
          "flex items-center gap-2 rounded-lg border bg-card p-3 hover:bg-muted/50 data-[drop-over=true]:bg-primary/10 data-[drop-over=true]:ring-1 data-[drop-over=true]:ring-primary/50",
          selected && "border-primary/60 bg-primary/5",
        )}
      >
        {checkbox}
        <button type="button" className="flex min-w-0 flex-1 items-center gap-3 text-left" onClick={() => onOpen(node.path)}>
          <FolderIcon className="size-8 shrink-0 text-primary/70" />
          <span className="min-w-0">
            <MiddleTruncate text={node.name} className="font-mono text-xs" />
            <span className="block text-xs text-muted-foreground">{count}</span>
          </span>
        </button>
        {actionsSlot}
      </li>
    );
  }
  return (
    <DenseRow
      liProps={liProps}
      selected={selected}
      expander={null}
      leading={checkbox}
      thumb={
        <div className="flex size-8 items-center justify-center rounded bg-muted text-primary/70">
          <FolderIcon className="size-4" />
        </div>
      }
      name={
        <button type="button" className="max-w-full truncate text-left hover:underline" onClick={() => onOpen(node.path)} aria-label={t("explorer.openFolder", { name: node.name })}>
          {node.name}/
        </button>
      }
      nameTitle={node.path}
      columns={explorerColumns(count, EMPTY_VALUE)}
      {...EXPLORER_SLOTS}
      kebab={actionsSlot ?? null}
    />
  );
}

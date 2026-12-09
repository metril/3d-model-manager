import { memo, useState } from "react";
import { ChevronDownIcon, ChevronRightIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { FileRow } from "@/components/model-detail/FileRow";
import { FileEntry, SELECT_CHECKBOX_CLASS, type FileEntryProps } from "@/components/model-detail/explorer/FileEntry";
import { FileThumb } from "@/components/model-detail/explorer/FileThumb";
import { fileMetaLine } from "@/components/model-detail/explorer/fileMeta";
import type { FileGroup } from "@/components/model-detail/explorer/groupFiles";
import { checkState, fileKey } from "@/components/model-detail/explorer/selection";
import { SendToPrinterButton } from "@/components/model-detail/SendToPrinterButton";
import { SliceFileButton } from "@/components/slice/SliceFileButton";
import { pickSliceableFile } from "@/components/slice/sliceable";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormatChip } from "@/components/ui/format-chip";
import { humanizeBytes } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { FileOut } from "@/api/types";

export interface FileGroupEntryProps extends Omit<FileEntryProps, "file" | "label" | "selected" | "onSelectedChange"> {
  group: FileGroup;
  /** Shown name (the stem, or folder/stem in flat search results). */
  groupLabel: string;
  selectedKeys: ReadonlySet<string>;
  onSelectedChange?: (file: FileOut, on: boolean) => void;
  onGroupSelectedChange?: (files: FileOut[], on: boolean) => void;
  /** Label for children (base name or full path). */
  childLabel: (file: FileOut) => string;
}

/** Merged one-line summary: triangles from the mesh/CAD file, plate/time/grams from the sliced one. */
function groupMeta(files: FileOut[]): string | null {
  const parts: string[] = [];
  const mesh = files.find((file) => (file.kind === "mesh" || file.kind === "cad") && file.meta?.triangle_count != null);
  if (mesh?.meta?.triangle_count != null) parts.push(`${mesh.meta.triangle_count} tris`);
  const sliced = files.find((file) => file.kind === "sliced");
  const slicedLine = sliced ? fileMetaLine(sliced) : null;
  if (slicedLine) parts.push(slicedLine);
  return parts.length ? parts.join(" · ") : null;
}

export const FileGroupEntry = memo(function FileGroupEntry({
  group,
  groupLabel,
  selectedKeys,
  onSelectedChange,
  onGroupSelectedChange,
  childLabel,
  ...entry
}: FileGroupEntryProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { files } = group;
  const { layout, model, selectable } = entry;
  const keys = files.map((file) => fileKey(file.id));
  const state = checkState(selectedKeys, keys);
  const sliced = files.find((file) => file.format === "gcode_3mf");
  const sliceSource = pickSliceableFile(files);
  const total = files.reduce((sum, file) => sum + file.size, 0);
  const meta = groupMeta(files);
  const thumbFile = files.find((file) => file.kind === "mesh" || file.kind === "cad") ?? files[0];

  const checkbox =
    selectable && onGroupSelectedChange ? (
      <Checkbox
        checked={state}
        className={SELECT_CHECKBOX_CLASS}
        onCheckedChange={(v) => onGroupSelectedChange(files, v === true)}
        aria-label={t("explorer.selectGroup", { name: groupLabel })}
      />
    ) : null;
  const chips = (
    <span className="flex flex-wrap items-center gap-1">
      {files.map((file) => (
        <FormatChip key={file.id} file={file} />
      ))}
    </span>
  );
  const primary = sliced ? (
    <SendToPrinterButton file={sliced} />
  ) : sliceSource ? (
    <SliceFileButton file={sliceSource} modelSlug={model.slug} />
  ) : null;
  const toggle = (
    <Button
      type="button"
      size="icon-sm"
      variant="ghost"
      aria-expanded={open}
      aria-label={t(open ? "explorer.collapse" : "explorer.expand", { name: groupLabel })}
      onClick={() => setOpen((prev) => !prev)}
    >
      {open ? <ChevronDownIcon className="size-4" /> : <ChevronRightIcon className="size-4" />}
    </Button>
  );
  const children = open ? (
    <ul role="list" className={cn("@container/files divide-y", layout === "grid" ? "mt-1 rounded-md border bg-card" : "mt-2 border-t")}>
      {files.map((file) => (
        <FileEntry
          key={file.id}
          {...entry}
          layout="list"
          nested
          file={file}
          label={childLabel(file)}
          selected={selectedKeys.has(fileKey(file.id))}
          onSelectedChange={onSelectedChange}
        />
      ))}
    </ul>
  ) : null;

  if (layout === "grid") {
    return (
      <li className={cn("flex min-w-0 flex-col gap-2 rounded-lg border bg-card p-3", open && "col-span-full", state !== false && "border-primary/60 bg-primary/5")}>
        <div className="flex items-start gap-2">
          {checkbox}
          <FileThumb file={thumbFile} className="size-16 shrink-0" />
          <div className="min-w-0 flex-1 space-y-1">
            <div className="truncate font-mono text-xs" title={groupLabel}>
              {groupLabel}
            </div>
            {chips}
            <div className="text-[11px] text-muted-foreground">
              {t("explorer.variant", { count: files.length })} · {humanizeBytes(total)}
            </div>
          </div>
        </div>
        {meta ? <div className="truncate text-[11px] text-muted-foreground">{meta}</div> : null}
        <div className="flex items-center gap-1">
          {primary}
          {toggle}
        </div>
        {children}
      </li>
    );
  }

  return (
    <FileRow
      selected={state !== false}
      thumb={<FileThumb file={thumbFile} />}
      leading={checkbox}
      path={groupLabel}
      meta={meta}
      facts={
        <>
          {chips}
          <span>{t("explorer.variant", { count: files.length })}</span>
          <span>{humanizeBytes(total)}</span>
        </>
      }
      actions={
        <>
          {primary}
          {toggle}
        </>
      }
      below={children ?? undefined}
    />
  );
});

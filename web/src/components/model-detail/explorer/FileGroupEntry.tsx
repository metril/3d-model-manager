import { memo, useContext, useState } from "react";
import { BoxesIcon, ChevronRightIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { canAddToSession, useOrcaSlicerEnabled, useOrcaSlicerSession } from "@/api/orcaslicer";
import { DesignSourceChip, RowSourceChip } from "@/components/model-detail/explorer/DesignSourceChip";
import { FileEntry, SELECT_CHECKBOX_CLASS, type FileEntryProps } from "@/components/model-detail/explorer/FileEntry";
import { FileThumb } from "@/components/model-detail/explorer/FileThumb";
import { fileMetaLine } from "@/components/model-detail/explorer/fileMeta";
import { otherOrcaVariants, pickGroupThumb, pickOrcaVariant, type FileGroup } from "@/components/model-detail/explorer/groupFiles";
import { RevealContext } from "@/components/model-detail/explorer/explorerContext";
import { checkState, fileKey } from "@/components/model-detail/explorer/selection";
import { useFileRowActions } from "@/components/model-detail/explorer/useFileRowActions";
import { baseName } from "@/components/model-detail/explorer/tree";
import { byPickOrder } from "@/lib/slicers";
import { pickSliceableFile } from "@/components/slice/sliceable";
import { useOrcaSlicerLauncher } from "@/components/orcaslicer/useOrcaSlicerLauncher";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { EXPLORER_SLOTS, explorerColumns } from "./rowLayout";
import { DenseRow } from "@/components/ui/dense-row";
import { FormatChip } from "@/components/ui/format-chip";
import { AiSlicedChip } from "@/components/model-detail/explorer/AiSlicedChip";
import type { OverflowGroup } from "@/components/ui/overflow-menu";
import { SplitButton } from "@/components/ui/split-button";
import { formatDate, humanizeBytes } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { FileOut } from "@/api/types";
import { MiddleTruncate } from "@/components/ui/middle-truncate";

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
  const { files } = group;
  // A reveal of one of our files opens the group (state adjusted during render, once per request).
  const reveal = useContext(RevealContext);
  const [open, setOpen] = useState(() => !!reveal && files.some((file) => file.id === reveal.id));
  const [seenReveal, setSeenReveal] = useState(reveal);
  if (reveal !== seenReveal) {
    setSeenReveal(reveal);
    if (reveal && files.some((file) => file.id === reveal.id)) setOpen(true);
  }
  const { layout, model, selectable } = entry;
  const keys = files.map((file) => fileKey(file.id));
  const state = checkState(selectedKeys, keys);
  // Files sliced by AI are never picked for the group: a person opens their own row.
  // The newest, by id: renaming changes nothing.
  const sliced = files
    .filter((file) => file.format === "gcode_3mf" && !file.source_meta?.ai_made)
    .sort(byPickOrder)[0];
  // The group's one primary action follows its most advanced member: sliced -> Print, else Slice.
  const leadFile = sliced ?? pickSliceableFile(files) ?? [...files].sort(byPickOrder)[0];
  const lead = useFileRowActions({
    file: leadFile,
    model,
    onViewIn3D: entry.onViewIn3D,
    onArrange: entry.onArrange,
    organizeItems: undefined,
    onDelete: undefined,
    onPreview: undefined,
  });
  const total = files.reduce((sum, file) => sum + file.size, 0);
  const meta = groupMeta(files);
  const thumbFile = pickGroupThumb(files);

  // OrcaSlicer acts on ONE variant of the group: the 3MF project, else the mesh/CAD file.
  const orcaEnabled = useOrcaSlicerEnabled();
  const orca = useOrcaSlicerLauncher(model.slug, orcaEnabled);
  const session = useOrcaSlicerSession({ enabled: orcaEnabled }).data;
  const variant = pickOrcaVariant(files);
  const others = otherOrcaVariants(files, variant);
  const orcaGroup: OverflowGroup = {
    items: variant
      ? [
          { id: "orca-open", label: t("explorer.group.openVariant", { name: baseName(variant.rel_path) }), icon: BoxesIcon, hidden: !orcaEnabled, onSelect: () => orca.launch([variant]) },
          {
            id: "orca-add",
            label: t("explorer.group.addVariant", { name: baseName(variant.rel_path) }),
            icon: BoxesIcon,
            hidden: !orcaEnabled || !canAddToSession(session, model.slug, variant.id),
            onSelect: () => orca.add([variant]),
          },
          ...others.map((other) => ({
            id: `orca-instead-${other.id}`,
            label: t("explorer.group.addInstead", { name: baseName(other.rel_path) }),
            icon: BoxesIcon,
            hidden: !orcaEnabled || !canAddToSession(session, model.slug, other.id),
            onSelect: () => orca.add([other]),
          })),
        ]
      : [],
  };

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
    <>
      {files.map((file) => <FormatChip key={file.id} file={file} />)}
      <AiSlicedChip files={files} />
    </>
  );
  // A collapsed group would otherwise hide that one of its files is the source.
  const sourceLabel = files.find((file) => file.design_source_label)?.design_source_label;
  const split = (
    <SplitButton
      fill={layout !== "grid"}
      primaryLabel={lead.primary?.label}
      primaryIcon={lead.primary?.icon}
      primaryAriaLabel={lead.primary ? t("explorer.primary.aria", { action: lead.primary.label, path: leadFile.rel_path }) : undefined}
      onPrimary={lead.primary?.onClick}
      groups={[orcaGroup, ...lead.splitGroups.slice(1)]}
      menuAriaLabel={t("explorer.moreWaysToOpen", { path: groupLabel })}
      dialogs={
        <>
          {lead.dialogs}
          {orca.dialog}
        </>
      }
    />
  );
  const children = open ? (
    <ul role="list" className={cn("@container/files", layout === "grid" ? "mt-1 rounded-md border bg-card" : "border-t")}>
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
  const toggle = (
    <Button
      type="button"
      size="icon-xs"
      variant="ghost"
      aria-expanded={open}
      aria-label={t(open ? "explorer.collapse" : "explorer.expand", { name: groupLabel })}
      onClick={() => setOpen((prev) => !prev)}
    >
      <ChevronRightIcon className={cn("size-3.5 transition-transform", open && "rotate-90")} />
    </Button>
  );

  if (layout === "grid") {
    return (
      <li className={cn("flex min-w-0 flex-col gap-2 rounded-lg border bg-card p-3", open && "col-span-full", state !== false && "border-primary/60 bg-primary/5")}>
        <div className="flex items-start gap-2">
          {checkbox}
          <FileThumb file={thumbFile} className="size-16 shrink-0" />
          <div className="min-w-0 flex-1 space-y-1">
            <MiddleTruncate text={groupLabel} className="font-mono text-xs" />
            <span className="flex flex-wrap items-center gap-1">{chips}{sourceLabel ? <DesignSourceChip label={sourceLabel} /> : null}</span>
            <div className="text-[11px] text-muted-foreground">
              {t("explorer.variant", { count: files.length })} · {humanizeBytes(total)}
            </div>
          </div>
        </div>
        {meta ? <div className="truncate text-[11px] text-muted-foreground" title={meta}>{meta}</div> : null}
        <div className="flex items-center gap-1">
          {split}
          {toggle}
        </div>
        {children}
      </li>
    );
  }

  return (
    <DenseRow
      selected={state !== false}
      expander={toggle}
      leading={checkbox}
      thumb={<FileThumb file={thumbFile} className="size-8" />}
      name={
        sourceLabel ? (
          <span className="flex min-w-0 items-center gap-2">
            <span className="min-w-0">
              <MiddleTruncate text={groupLabel} />
            </span>
            <RowSourceChip label={sourceLabel} placement="beside" />
          </span>
        ) : (
          <MiddleTruncate text={groupLabel} />
        )
      }
      nameTitle={groupLabel}
      meta={
        <>
          <span className="flex shrink-0 items-center gap-1">{chips}</span>
          {meta ? <span className="truncate">{meta}</span> : null}
        </>
      }
      columns={explorerColumns(
        humanizeBytes(total),
        formatDate(files.reduce((latest, f) => (f.mtime && (!latest || f.mtime > latest) ? f.mtime : latest), null as string | null)),
      )}
      {...EXPLORER_SLOTS}
      trailing={split}
      kebab={null}
      below={
        sourceLabel || children ? (
          <>
            {sourceLabel ? <RowSourceChip label={sourceLabel} placement="under" /> : null}
            {children}
          </>
        ) : undefined
      }
    />
  );
});

import { useState, type ReactNode } from "react";
import { EyeIcon, PrinterIcon, ScissorsIcon, type LucideIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAuth } from "@/api/auth";
import { useQueuePipelines } from "@/api/pipelines";
import { isSliceable } from "@/components/slice/sliceable";
import { canSliceModel } from "@/components/model-detail/permissions";
import { useFeatures } from "@/api/features";
import { usePrinters } from "@/api/printers";
import type { FileOut, ModelDetail } from "@/api/types";
import { useFileActionItems } from "@/components/model-detail/useFileActionItems";
import { useOpenInSlicer } from "@/components/model-detail/useOpenInSlicer";
import { primaryActionKind, type PrimaryActionKind } from "@/components/model-detail/explorer/primaryAction";
import { PrintDialog } from "@/components/print/PrintDialog";
import { SliceDialog } from "@/components/slice/SliceDialog";
import type { OverflowGroup, OverflowItem } from "@/components/ui/overflow-menu";
import { isSlicerEligible, SLICER_OPTIONS } from "@/lib/slicers";

const PRIMARY_ICON: Record<PrimaryActionKind, LucideIcon> = { print: PrinterIcon, slice: ScissorsIcon, preview: EyeIcon };
const ORCA_IDS = new Set(["orca", "orca-add"]);

export interface FileRowActions {
  primary: { kind: PrimaryActionKind; label: string; ariaLabel: string; icon: LucideIcon; onClick: () => void } | null;
  /** The split button's dropdown: OrcaSlicer open/add, desktop slicers, slice-and-print. */
  splitGroups: OverflowGroup[];
  /** The kebab menu: view/arrange/download/cover, organize, delete. */
  kebabGroups: OverflowGroup[];
  dialogs: ReactNode;
}

/** Everything a one-line file row needs: its one primary action by file kind, the split-button
 * dropdown, the kebab menu and the dialogs those actions own. */
export function useFileRowActions({
  file,
  model,
  onViewIn3D,
  onArrange,
  organizeItems,
  onDelete,
  onPreview,
}: {
  file: FileOut;
  model: ModelDetail;
  onViewIn3D?: (file: FileOut) => void;
  onArrange?: (file: FileOut) => void;
  organizeItems?: (file: FileOut) => OverflowItem[];
  onDelete?: (file: FileOut) => void;
  onPreview?: (file: FileOut) => void;
}): FileRowActions {
  const { t } = useTranslation();
  const features = useFeatures();
  const auth = useAuth();
  const { can, canPrinter } = auth;
  const printerEnabled = !!features.data?.printer_enabled;
  const printers = usePrinters({ enabled: printerEnabled });
  const canPrint = printerEnabled && (printers.data ?? []).some((p) => canPrinter(p.id, "print"));
  const slicerUsable = !!features.data?.slicer_configured && can("printers:print");
  const canSlice = slicerUsable && canSliceModel(auth, model);
  const queuePipelines = useQueuePipelines(slicerUsable && !canSlice && isSliceable(file));
  const [queuePipelineOpen, setQueuePipelineOpen] = useState(false);
  const [sliceOpen, setSliceOpen] = useState(false);
  const [printOpen, setPrintOpen] = useState(false);
  const { fileItems, dangerItems, dialogs: itemDialogs } = useFileActionItems({
    file,
    model,
    isDoc: file.kind === "doc",
    onViewIn3D,
    onArrange,
    onDelete,
  });
  const { openIn } = useOpenInSlicer(file);

  const kind = primaryActionKind(file, { canPrint, canSlice, canPrintSource: slicerUsable && canPrint });
  const onClick = () => {
    if (kind === "print") setPrintOpen(true);
    else if (kind === "slice") setSliceOpen(true);
    else if (kind === "preview") onPreview?.(file);
  };
  const label = kind ? t(`explorer.primary.${kind}`) : "";
  const primary =
    kind && (kind !== "preview" || onPreview)
      ? { kind, label, ariaLabel: t("explorer.primary.aria", { action: label, path: file.rel_path }), icon: PRIMARY_ICON[kind], onClick }
      : null;

  const slicerEligible = !!file.verified_at && isSlicerEligible(file);
  const splitGroups: OverflowGroup[] = [
    { items: fileItems.filter((item) => ORCA_IDS.has(item.id)) },
    {
      items: [
        {
          id: "slice-print",
          label: t("explorer.sliceAndPrint"),
          icon: PrinterIcon,
          hidden: kind === "print" || !canPrint || !slicerUsable || !slicerEligible || file.format === "gcode_3mf",
          onSelect: () => setPrintOpen(true),
        },
        {
          id: "queue-pipeline",
          label: t("sliceFile.queuePipeline"),
          icon: PrinterIcon,
          hidden: queuePipelines.length === 0,
          onSelect: () => setQueuePipelineOpen(true),
        },
        ...SLICER_OPTIONS.map((slicer) => ({
          id: `slicer-${slicer.id}`,
          label: t("mdSlicer.openIn", { slicer: slicer.label }),
          hidden: !slicerEligible,
          onSelect: () => void openIn(slicer),
        })),
      ],
    },
  ];
  const kebabGroups: OverflowGroup[] = [
    { label: t("common.groupFile"), items: fileItems.filter((item) => !ORCA_IDS.has(item.id)) },
    { label: t("common.groupOrganize"), items: organizeItems?.(file) ?? [] },
    { label: t("common.groupDanger"), items: dangerItems },
  ];

  const dialogs = (
    <>
      {itemDialogs}
      {sliceOpen ? <SliceDialog open onOpenChange={setSliceOpen} file={file} modelSlug={model.slug} /> : null}
      {queuePipelineOpen ? <SliceDialog open onOpenChange={setQueuePipelineOpen} file={file} modelSlug={model.slug} queueOnly /> : null}
      {printOpen ? (
        <PrintDialog open onOpenChange={setPrintOpen} source={{ kind: "file", fileId: file.id, format: file.format }} sliceOnly={file.format !== "gcode_3mf"} />
      ) : null}
    </>
  );
  return { primary, splitGroups, kebabGroups, dialogs };
}

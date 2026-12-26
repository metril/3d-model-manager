import { useTranslation } from "react-i18next";
import { ArrowLeftIcon, LoaderCircleIcon } from "lucide-react";

import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { SegmentedControl } from "@/components/viewer/SegmentedControl";
import { PlatePanel } from "@/components/model-detail/PlatePanel";
import { PlaceholderCard, ViewerStage, type ViewerStageProps } from "@/components/viewer/ViewerStage";
import type { StudioSelection } from "@/components/model-detail/studioSelection";
import type { AssemblyViewState } from "@/components/viewer/assembly/useAssemblyView";
import type { FileOut } from "@/api/types";

type StageProps = Omit<ViewerStageProps, "variant" | "showWindowButtons">;

function FileState({ file, fill = false }: { file: FileOut; fill?: boolean }) {
  const { t } = useTranslation();
  if (file.kind === "sliced") return <PlatePanel file={file} fill={fill} autoPreview />;

  if (file.format === "gcode") {
    return (
      <PlaceholderCard
        title={t("mdStudio.gcodeTitle")}
        description={t("mdStudio.gcodeDesc")}
      />
    );
  }

  switch (file.glb_status) {
    case "pending":
      return (
        <Card className="mx-auto mt-8 max-w-md">
          <CardHeader className="items-center text-center">
            <LoaderCircleIcon className="mx-auto mb-2 size-6 animate-spin text-muted-foreground" />
            <CardTitle>{t("mdStudio.preparing")}</CardTitle>
            {/* The app-wide SSE connection (`EventsProvider`) invalidates the
                `["models"]` query when the conversion job finishes, which
                refetches this model with the new `glb_status` — no polling
                needed here. */}
          </CardHeader>
        </Card>
      );
    case "failed":
      return (
        <PlaceholderCard
          destructive
          title={t("mdStudio.failedTitle")}
          description={t("mdStudio.failedDesc")}
        />
      );
    case "unsupported":
    default:
      return (
        <PlaceholderCard
          title={t("mdStudio.noPreviewTitle")}
          description={t("mdStudio.noPreviewDesc")}
        />
      );
  }
}

/** The studio's viewing surface (R13a re-chrome): a pure switch on the rail's
 * current selection. The assembly view reuses the exact `ViewerStage` the
 * old `MeshSection` rendered (pop-out window buttons kept). The sliced-plate
 * strip that used to render underneath it here has moved to the right
 * column's `GcodeProfilesCard` (still `PlatePanel`, just relocated) -- this
 * surface no longer needs `slicedFiles` at all. */
export function StudioSurface({
  selection,
  hasGlb,
  otherFiles,
  stageProps,
  onSelectAssembly,
  onSelectFile,
  fill = false,
  assembly = null,
  showSaved = false,
  onSelectSaved,
}: {
  /** The version's saved assembly, if it has one. */
  assembly?: AssemblyViewState | null;
  showSaved?: boolean;
  onSelectSaved?: () => void;
  /** Stretch the viewer to its container's height (dock panel) instead of the
   * fixed inline height. */
  fill?: boolean;
  selection: StudioSelection | undefined;
  hasGlb: boolean;
  otherFiles: FileOut[];
  stageProps: StageProps;
  /** R13c "View in 3D" hand-off: returns the surface to the combined
   * assembly view. Only rendered as a chip when a single file is selected
   * AND the model actually has an assembly to go back to. */
  onSelectAssembly: () => void;
  onSelectFile?: (file: FileOut) => void;
}) {
  const { t } = useTranslation();
  const sliced = otherFiles.filter((f) => f.kind === "sliced");
  const modes = [
    ...(assembly ? (["saved"] as const) : []),
    ...(hasGlb ? (["model"] as const) : []),
    ...(sliced.length > 0 && onSelectFile ? (["sliced"] as const) : []),
  ];
  const canToggle = modes.length > 1 && (assembly !== null || (hasGlb && sliced.length > 0));
  const toggle = canToggle ? (
    <div className="flex shrink-0 flex-wrap items-center gap-2">
      <SegmentedControl
        label={t("mdStudio.viewerMode")}
        options={modes}
        labels={{ saved: t("viewer.assembly.tab"), model: t("mdStudio.model"), sliced: t("mdStudio.sliced") }}
        value={showSaved ? "saved" : selection?.type === "assembly" ? "model" : selection?.type === "file" && sliced.some((f) => f.id === selection.id) ? "sliced" : null}
        onChange={(next) => {
          if (next === "saved") onSelectSaved?.();
          else if (next === "model") onSelectAssembly();
          else onSelectFile?.(sliced.find((f) => selection?.type === "file" && f.id === selection.id) ?? sliced[0]);
        }}
      />
      {!showSaved && selection?.type === "file" && sliced.length > 1 && (
        <select
          aria-label={t("mdStudio.slicedFile")}
          className="h-7 max-w-48 rounded-md border border-border bg-card ps-1 text-xs"
          value={selection.id}
          onChange={(e) => {
            const f = sliced.find((x) => x.id === Number(e.target.value));
            if (f) onSelectFile?.(f);
          }}
        >
          {sliced.map((f) => (
            <option key={f.id} value={f.id}>
              {f.rel_path.split("/").pop()}
            </option>
          ))}
        </select>
      )}
    </div>
  ) : null;
  if (!selection && !showSaved) {
    return (
      <PlaceholderCard
        title={t("mdStudio.noFilesTitle")}
        description={t("mdStudio.noFilesDesc")}
      />
    );
  }

  if (showSaved || (selection?.type === "assembly" && hasGlb)) {
    return (
      <div className={fill ? "flex h-full min-h-0 min-w-0 flex-col gap-4" : "flex min-w-0 flex-col gap-4"}>
        {toggle}
        <div className={fill ? "flex min-h-0 flex-1 flex-col" : undefined}>
          <ViewerStage {...stageProps} assembly={showSaved ? assembly : null} variant={fill ? "window" : "inline"} showWindowButtons />
        </div>
      </div>
    );
  }

  const file = otherFiles.find((candidate) => selection?.type === "file" && candidate.id === selection.id);
  if (!file) {
    return (
      <PlaceholderCard
        title={t("mdStudio.noFilesTitle")}
        description={t("mdStudio.noFilesDesc")}
      />
    );
  }

  return (
    <div className={fill ? "flex h-full min-h-0 min-w-0 flex-col gap-2" : "flex min-w-0 flex-col gap-2"}>
      {toggle}
      {hasGlb && !toggle && (
        <button
          type="button"
          onClick={onSelectAssembly}
          className="inline-flex w-fit items-center gap-1 rounded-full border border-border bg-card px-3 py-1 text-xs text-muted-foreground outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <ArrowLeftIcon className="size-3.5" />
          {t("mdStudio.back")}
        </button>
      )}
      <div className={fill ? "h-full min-h-0 flex-1" : undefined}>
        <FileState file={file} fill={fill} />
      </div>
    </div>
  );
}

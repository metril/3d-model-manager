/**
 * The one-modal print flow (P5 Task 11): replaces `SendToPrinterDialog`
 * everywhere it was launched from. Five steps in a left rail -- Source,
 * Plate, Profile, Filament, Send -- fed by a single live `POST /print/plan`
 * (re-fetched on every plate/printer/override change) and finished by
 * `POST /print/send` (or `useEnqueueModel` for "Add to queue", which only
 * touches the model's existing per-model queue -- no plate/printer/mapping
 * is persisted there until P6 adds recipes).
 *
 * `source` decides what the dialog already knows:
 * - `file`: a specific sliced file -- Source step skipped entirely.
 * - `model`: a model with one or more sliced files on its current revision
 *   -- Source is skipped when there's exactly one, else it's a plain file
 *   picker (no model search needed, the model's already chosen).
 * - `archive`: relaunches an archived run via `POST /archives/{id}/
 *   reprint` for the INITIAL plan (seeds plate/printer/overrides from the
 *   archived mapping), then behaves like `file` for anything after.
 * - `pick`: nothing known yet -- Source is a model search, then that
 *   model's sliced files.
 *
 * On first landing (and only once, so it never fights a manual rail
 * click), the dialog skips forward past any step that has nothing to
 * decide: Source when it doesn't apply, Plate when the file has only one
 * plate, and Profile always (its default, "As sliced", needs no further
 * input -- a recipe is still reached via a manual rail click). Every step
 * stays reachable from the rail regardless.
 *
 * P6 Task 11 adds the Profile step's other option: a recipe (filtered to
 * ones whose printer profile matches the plan's printer, or all when none
 * is chosen yet). Picking one swaps the Send step's "Send now" for "Slice
 * and send" (enqueues at the front, state `waiting` -- the dispatcher
 * slices then sends) / "Add to queue" (appends, state `ready`), both via
 * `useEnqueue`, and the Plate/Filament steps -- which need an already-
 * sliced file -- collapse to "Mapped after slicing" instead of calling
 * `/print/plan`.
 */
import { useCallback, useMemo, useState, useRef } from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { useAuth } from "@/api/auth";
import { api, ApiError } from "@/api/client";
import { useCostCenters, useFinanceConfig } from "@/api/finance";
import { BedFitChip } from "@/components/slice/BedFitChip";
import { useCreateBatch, useDispatchBatch, useEnqueue, useEnqueuePlates } from "@/api/queue";
import { useFeatures } from "@/api/features";
import { useModelSearchQuery, useRecentModelsQuery } from "@/api/library";
import { canPrinter as canOnPrinter, needsReview, mayJumpQueue } from "@/lib/permissions";
import { amsSlotLabel } from "@/lib/amsSlot";
import { asPrintHold, holdOfError } from "@/lib/printHold";
import { useMountedWhileOpen } from "@/lib/useMountedWhileOpen";
import { usePrintPlan, useReprint, useSendPrint } from "@/api/printFlow";
import { usePrinterStatus, usePrinters } from "@/api/printers";
import { useFileBedFit, useFilePlates, useRecipes, useSlicerHealth } from "@/api/slicing";
import { PauseWarning } from "@/components/print/PauseWarning";
import { PlatePicker } from "@/components/print/PlatePicker";
import { plateForFile, selectablePlates } from "@/components/viewer/plates";
import type { BlobFormat, FileOut, PlanFilament, PlanOut, QueueEnqueueBody, QueueEnqueuePlatesBody, PlanFilamentStatus, SettingOverrides } from "@/api/types";
import { SchedulingSection } from "@/components/print/SchedulingSection";
import { TrayPicker, type TrayChoice } from "@/components/print/TrayPicker";
import { PrinterPicker } from "@/components/slice/PrinterPicker";
import { PrintSettingsPanel } from "@/components/print/PrintSettingsPanel";
import { printerBlock, sliceFields, type SettingsBase } from "@/components/print/printSettings";
import { useFilamentOptions } from "@/components/print/useFilamentOptions";
import { RecipeProcessLine } from "@/components/slice/RecipeProcess";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { FilamentChip } from "@/components/ui/filament-chip";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { SpecRow } from "@/components/ui/spec-row";
import { draftToFields, EMPTY_SCHEDULE, isScheduleSet, NO_BATCH, type BatchChoice, type ScheduleDraft } from "@/lib/schedule";
import { filterByName, isLoadedTray, sortPresets } from "@/lib/presetList";
import { cn } from "@/lib/utils";
import { useChanged } from "@/hooks/useChanged";
import { formatCost, humanizeDuration, useDebouncedValue } from "@/lib/format";

export type PrintSource =
  | { kind: "file"; fileId: number; format?: string }
  | { kind: "model"; modelId: number }
  | { kind: "archive"; archiveId: number }
  | { kind: "pick" };

const STEPS = ["source", "plate", "profile", "filament", "send"] as const;
const SOURCE = 0;
const PLATE = 1;
const PROFILE = 2;
const FILAMENT = 3;
const SEND = 4;

const STATUS_STYLE: Record<PlanFilamentStatus, string> = {
  ok: "border-border",
  color: "border-warning/50 bg-warning/10",
  type: "border-destructive/50 bg-destructive/10",
  none: "border-destructive/50 bg-destructive/10",
};

// "As sliced" picks from the model's already-sliced files; choosing a
// recipe picks from its sliceable sources instead (the recipe does its
// own slicing).
const AS_SLICED_FORMATS: BlobFormat[] = ["gcode_3mf"];
const RECIPE_SOURCE_FORMATS: BlobFormat[] = ["3mf", "stl", "step", "obj", "iges"];

/** The model's files matching `formats` on its current revision -- used by
 * the `model`/`pick` sources' file picker. Keyed under `["revisions", id]`, so
 * a new revision or upload invalidates it. */
function useModelSourceFiles(modelId: number | null, formats: BlobFormat[]) {
  const current = useQuery({
    queryKey: ["revisions", modelId ?? undefined, "current-files"] as const,
    queryFn: () => api.get<FileOut[]>(`/models/${modelId}/files`),
    enabled: modelId != null,
  });
  const matching = useMemo(
    () => (Array.isArray(current.data) ? current.data : []).filter((f) => formats.includes(f.format)),
    [current.data, formats],
  );
  // Files sliced by AI are printed only from their own row in the file list.
  const files = useMemo(() => matching.filter((f) => !f.source_meta?.ai_made), [matching]);
  return { files, aiOnly: files.length === 0 && matching.length > 0, isLoading: current.isLoading };
}

function Rail({ step, onStep }: { step: number; onStep: (i: number) => void }) {
  const { t } = useTranslation();
  return (
    <ol className="flex w-40 shrink-0 flex-col gap-0.5 border-r border-border pr-3">
      {STEPS.map((stepId, i) => {
        const label = t(`printDialog.steps.${stepId}`);
        return (
        <li key={stepId}>
          <button
            type="button"
            onClick={() => onStep(i)}
            aria-current={i === step ? "step" : undefined}
            aria-label={label}
            className={cn(
              "flex w-full items-center gap-2 rounded-[6px] px-2 py-1.5 text-left text-sm",
              i === step
                ? "border-l-2 border-primary bg-accent/40 font-medium text-foreground"
                : "border-l-2 border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            <span className="label-caps w-4 shrink-0 font-mono">{i + 1}</span>
            {label}
          </button>
        </li>
        );
      })}
    </ol>
  );
}

function FilamentRow({
  filament,
  trays,
  onOverride,
}: {
  filament: PlanFilament;
  trays: TrayChoice[];
  onOverride: (filamentId: number, tray: number) => void;
}) {
  const { t } = useTranslation();
  return (
    <div
      className={cn("flex flex-wrap items-center gap-3 rounded-[6px] border p-2", STATUS_STYLE[filament.status])}
      data-status={filament.status}
    >
      <FilamentChip color={filament.color ?? undefined} material={filament.type ?? t("printDialog.filament")} />
      <span className="font-mono text-xs tabular-nums text-muted-foreground">
        {filament.grams != null ? `${Math.round(filament.grams)} g` : "— g"}
      </span>
      {filament.spool ? (
        <span className="text-xs text-muted-foreground">
          {filament.spool.color_name ?? filament.spool.brand ?? t("printDialog.spool")} #{filament.spool.id}
        </span>
      ) : null}
      {filament.status !== "ok" ? (
        <span className="text-xs text-destructive">
          {filament.status === "none" ? t("printDialog.noTray") : filament.status === "type" ? t("printDialog.typeMismatch") : null}
        </span>
      ) : null}
      <div className="ml-auto">
        <TrayPicker
          trays={trays}
          selected={filament.tray ?? null}
          onChange={(tray) => onOverride(filament.filament_id, tray)}
          ariaLabel={t("printDialog.trayFor", { type: filament.type ?? t("printDialog.filamentLower") })}
        />
      </div>
    </div>
  );
}

function PrintDialogBody({
  open,
  onOpenChange,
  source,
  onSent,
  printerId: printerIdProp,
  sliceOnly: sliceOnlyProp = false,
  initialPlate,
  initialFileId,
  initialAllPlates = false,
  initialCopies,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  source: PrintSource;
  onSent?: () => void;
  /** Seeds the printer selection (e.g. launched from a printer card). */
  printerId?: number;
  /** The chosen file is an unsliced source: start in recipe mode. */
  sliceOnly?: boolean;
  /** Seeds the plate selection (e.g. the plate a just-finished slice produced). */
  initialPlate?: number | null;
  /** The file `initialPlate` was picked on; the seed applies only while that file is the effective one. */
  initialFileId?: number | null;
  /** Start with "All plates" selected (e.g. the viewer's all-plates view). */
  initialAllPlates?: boolean;
  /** Seeds the number of copies, which is then offered for a sliced file too. */
  initialCopies?: number;
}) {
  // A file source's format: passed by the caller, else fetched.
  const passedFormat = source.kind === "file" ? source.format : undefined;
  const fileQuery = useQuery({
    queryKey: ["files", "format", source.kind === "file" ? source.fileId : null] as const,
    queryFn: () => api.get<{ format: string }>(`/files/${source.kind === "file" ? source.fileId : 0}`),
    enabled: open && source.kind === "file" && passedFormat == null,
  });
  const fileFormat = passedFormat ?? fileQuery.data?.format;
  const [step, setStep] = useState(0);
  const [autoAdvanced, setAutoAdvanced] = useState(false);
  const [pickedModelId, setPickedModelId] = useState<number | null>(null);
  const [pickedFileId, setPickedFileId] = useState<number | null>(null);
  const [plate, setPlate] = useState<number | null>(null);
  const [printerId, setPrinterId] = useState<number | null>(printerIdProp ?? null);
  // Explicit "All plates" / "Any available printer" choices.
  const [allPlates, setAllPlates] = useState(initialAllPlates);
  const [anyPrinter, setAnyPrinter] = useState(false);
  const [sliceOnly, setSliceOnly] = useState(sliceOnlyProp);
  const [overrides, setOverrides] = useState<Record<number, number>>({});
  const [bedLevelling, setBedLevelling] = useState(true);
  const [flowCali, setFlowCali] = useState(true);
  const [timelapse, setTimelapse] = useState(false);
  const [optionsSeeded, setOptionsSeeded] = useState(false);
  const [modelQuery, setModelQuery] = useState("");
  const [profileMode, setProfileMode] = useState<"as-sliced" | "recipe">("as-sliced");
  const [selectedRecipeId, setSelectedRecipeId] = useState<number | null>(null);
  // Explicit "Recipe" choice over the file's own settings (null = the default).
  const [baseChoice, setBaseChoice] = useState<"file" | "recipe" | null>(null);
  const [settingOverrides, setSettingOverrides] = useState<SettingOverrides>({});
  const [recipeSearch, setRecipeSearch] = useState("");
  const debouncedRecipeSearch = useDebouncedValue(recipeSearch, 250);
  const [copies, setCopies] = useState(initialCopies ?? 1);
  const [costCenterId, setCostCenterId] = useState<number | null>(null);
  const [costCenterSeeded, setCostCenterSeeded] = useState(false);
  // T4: collapsed-by-default scheduling section; untouched = payload unchanged.
  const [schedOpen, setSchedOpen] = useState(false);
  const [sched, setSched] = useState<ScheduleDraft>(EMPTY_SCHEDULE);
  const [batchChoice, setBatchChoice] = useState<BatchChoice>(NO_BATCH);
  // Set by direct user choices (plate/printer/options/...); auto-seeded defaults do not count.
  const [touched, setTouched] = useState(false);



  const modelIdForFiles = source.kind === "model" ? source.modelId : pickedModelId;

  const features = useFeatures();
  const allPrintersQ = usePrinters();
  const canPrinter = useAuth().canPrinter;
  const slicerConfigured = !!features.data?.slicer_configured;
  const gcodeFiles = useModelSourceFiles(modelIdForFiles, AS_SLICED_FORMATS);
  const sourceFiles = useModelSourceFiles(modelIdForFiles, RECIPE_SOURCE_FORMATS);
  const slicedFiles = profileMode === "recipe" ? sourceFiles : gcodeFiles;
  // A model with only unsliced sources (and a slicer to slice them) goes
  // straight to recipe mode instead of an empty "no files" list.
  const autoFileId = slicedFiles.files.length === 1 ? slicedFiles.files[0].id : null;

  const resolvedFileId =
    source.kind === "file" ? source.fileId : source.kind !== "archive" ? pickedFileId ?? autoFileId : null;

  const [archiveFileId, setArchiveFileId] = useState<number | null>(null);
  const [forcedFor, setForcedFor] = useState<number | null>(null);
  const [refusedFor, setRefusedFor] = useState<number | null>(null);
  // The draft batch a refused dispatch left behind; a retry re-dispatches it.
  const [draftBatchId, setDraftBatchId] = useState<number | null>(null);
  const reprint = useReprint(source.kind === "archive" ? source.archiveId : null);


  const effectiveFileId = source.kind === "archive" ? archiveFileId : resolvedFileId;
  const usingReprintPlan = source.kind === "archive" && archiveFileId == null;
  // A different file (pick mode: new model/file) invalidates the chosen plate.
  // Plates (and the blob hash for their thumbnails/GLBs) of the chosen file:
  // an unsliced project lists them too, so the plate is picked BEFORE slicing.
  const filePlatesQ = useFilePlates(effectiveFileId, open);
  const blobHash = filePlatesQ.data?.blob_hash ?? null;
  const embedded = filePlatesQ.data?.embedded ?? null;
  // A file known to be an already-sliced gcode_3mf is always "as sliced".
  const effectiveIsSliced =
    source.kind === "file"
      ? fileFormat === "gcode_3mf"
      : effectiveFileId != null && gcodeFiles.files.some((f) => f.id === effectiveFileId);

  const formatUnknown = source.kind === "file" && fileFormat == null;
  // What the settings come from: an already-sliced file prints as is; a file
  // with embedded settings keeps them unless "Recipe" is explicitly chosen.
  const settingsBase: SettingsBase =
    effectiveIsSliced || profileMode !== "recipe" ? "sliced" : embedded && baseChoice !== "recipe" ? "file" : "recipe";
  const recipePlates = selectablePlates(filePlatesQ.data?.plates);

  // `plate`/`printerId` state only holds an EXPLICIT choice -- omitted from
  // the plan body (left `undefined`) until the person actually picks one,
  // so the plan's own defaults never trigger a second fetch under it (the
  // plan it already returned already reflects its own defaults).
  const planQuery = usePrintPlan(
    !usingReprintPlan && effectiveFileId != null && profileMode !== "recipe" && !(source.kind === "file" && (fileFormat == null || fileFormat !== "gcode_3mf"))
      ? { file_id: effectiveFileId, plate: plate ?? undefined, printer_id: printerId ?? undefined, overrides }
      : null,
  );
  const plan = usingReprintPlan ? reprint.data : profileMode === "recipe" ? undefined : planQuery.data;
  const planError = usingReprintPlan ? reprint.error : planQuery.error;
  // Recipe mode has no plan to default the printer from: use the only
  // printer the person can print on, if there is exactly one.
  const soleRecipePrinterId = (() => {
    if (profileMode !== "recipe" || !Array.isArray(allPrintersQ.data)) return null;
    const usable = allPrintersQ.data.filter((p) => canPrinter?.(p.id, "print") ?? true);
    return usable.length === 1 ? usable[0].id : null;
  })();
  const effectivePlate = plate ?? plan?.plate ?? null;
  const effectivePrinterId = anyPrinter ? null : printerId ?? plan?.printer_id ?? soleRecipePrinterId;
  // "All plates": one queue entry per plate (a recipe slices the project once).
  // A multi-plate recipe file with no plate picked yet counts as all plates.
  const plateList = profileMode === "recipe" ? recipePlates : plan?.plates ?? [];
  const allMode = plateList.length >= 2 && (allPlates || (profileMode === "recipe" && plate == null));
  // Specific printer + already-sliced file: each plate maps its own filaments.
  const perPlatePlans = useQueries({
    queries: plateList.map((p) => {
      const body = { file_id: effectiveFileId as number, plate: p.index, printer_id: effectivePrinterId ?? undefined, overrides };
      return {
        queryKey: ["print-plan", body] as const,
        queryFn: () => api.post<PlanOut>("/print/plan", body),
        enabled: allMode && profileMode !== "recipe" && !usingReprintPlan && !anyPrinter && effectiveFileId != null,
      };
    }),
  });

  // State adjustments made during render (not in effects), in the order the
  // former effects ran. Each `useChanged` fires on mount and whenever its value changes.
  const fileSrcId = source.kind === "file" ? source.fileId : null;
  const modelSrcId = source.kind === "model" ? source.modelId : null;
  const archiveSrcId = source.kind === "archive" ? source.archiveId : null;
  // Reset everything when the dialog is relaunched for a different source
  // (or reopened) -- a stale plate/printer/override set from a previous
  // launch must not leak into this one.
  const [resetNow] = useChanged(
    JSON.stringify([open, printerIdProp, sliceOnlyProp, initialPlate, initialFileId, initialAllPlates, initialCopies, source.kind, fileSrcId, modelSrcId, archiveSrcId]),
  );
  if (resetNow && open) {
    setStep(source.kind === "pick" ? SOURCE : source.kind === "model" ? SOURCE : PLATE);
    setAutoAdvanced(false);
    setPickedModelId(null);
    setPickedFileId(null);
    setPlate(plateForFile(initialPlate, initialFileId, effectiveFileId));
    setPrinterId(printerIdProp ?? null);
    setAllPlates(initialAllPlates);
    setAnyPrinter(false);
    setSliceOnly(sliceOnlyProp);
    setOverrides({});
    setOptionsSeeded(false);
    setModelQuery("");
    setProfileMode(sliceOnlyProp ? "recipe" : "as-sliced");
    setSelectedRecipeId(null);
    setBaseChoice(null);
    setSettingOverrides({});
    setCopies(initialCopies ?? 1);
    setCostCenterId(null);
    setCostCenterSeeded(false);
    setSchedOpen(false);
    setSched(EMPTY_SCHEDULE);
    setBatchChoice(NO_BATCH);
    setTouched(false);
  }
  // Once a file source's format is known it decides the mode: sliced ->
  // as-sliced (never a recipe), anything else -> recipe.
  const [formatNow] = useChanged(JSON.stringify([open, source.kind, fileSrcId, fileFormat ?? null]));
  if (formatNow && open && source.kind === "file" && fileFormat != null) {
    const sliced = fileFormat === "gcode_3mf";
    setSliceOnly(!sliced);
    setProfileMode(sliced ? "as-sliced" : "recipe");
    setSelectedRecipeId(null);
  }
  // Picking a different model (pick mode) starts the mode decision over.
  const [pickNow] = useChanged(JSON.stringify([pickedModelId, source.kind, sliceOnlyProp]));
  if (pickNow && source.kind === "pick") {
    setSliceOnly(sliceOnlyProp);
    setProfileMode("as-sliced");
    setSelectedRecipeId(null);
    setPickedFileId(null);
  }
  // A model with only unsliced sources (and a slicer to slice them) goes
  // straight to recipe mode instead of an empty "no files" list.
  if (
    source.kind !== "file" &&
    source.kind !== "archive" &&
    modelIdForFiles != null &&
    !gcodeFiles.isLoading &&
    !sourceFiles.isLoading &&
    !sliceOnly &&
    slicerConfigured &&
    gcodeFiles.files.length === 0 &&
    sourceFiles.files.length > 0
  ) {
    setSliceOnly(true);
    setProfileMode("recipe");
  }
  if (source.kind === "archive" && reprint.data && archiveFileId == null) {
    setArchiveFileId(reprint.data.file_id);
    setPlate(reprint.data.plate);
    setPrinterId(reprint.data.printer_id);
    const seeded: Record<number, number> = {};
    for (const f of reprint.data.filaments) if (f.tray != null) seeded[f.filament_id] = f.tray;
    setOverrides(seeded);
  }
  // A different file (pick mode: new model/file) invalidates the chosen plate.
  const [fileChanged, prevFileId] = useChanged(effectiveFileId);
  if (fileChanged) {
    // First resolution included: a seed from another file must not stick.
    if (initialPlate && initialFileId != null && effectiveFileId != null && effectiveFileId !== initialFileId) setPlate(null);
    if (prevFileId != null && prevFileId !== effectiveFileId && source.kind !== "archive") {
      setPlate(null);
      setAutoAdvanced(false);
      // The choice and overrides belong to the previous file's embedded settings.
      setBaseChoice(null);
      setSettingOverrides({});
    }
  }
  // Seed the toggle defaults from the plan's own defaults exactly once, so
  // later refetches (an override, a plate change) never clobber what the
  // person already chose.
  if (plan && !optionsSeeded) {
    setBedLevelling(plan.options.bed_levelling);
    setFlowCali(plan.options.flow_cali);
    setTimelapse(plan.options.timelapse);
    setOptionsSeeded(true);
  }
  // Auto-advance past any step with nothing to decide, exactly once.
  // Recipe mode (an unsliced file) has no plan: it stops at Profile, where
  // the recipe is chosen.
  const recipeReady = profileMode === "recipe" && effectiveFileId != null;
  if ((plan || recipeReady) && !autoAdvanced && !(recipeReady && filePlatesQ.isLoading)) {
    let next = step;
    const sourceNeeded = source.kind === "pick" || (source.kind === "model" && slicedFiles.files.length > 1);
    if (next === SOURCE && !sourceNeeded) next = PLATE;
    // A plate picked in the viewer (seeded for this very file) is already decided.
    const seeded = initialPlate != null && plate != null && effectiveFileId === initialFileId;
    if (next === PLATE && (seeded || (recipeReady ? recipePlates.length < 2 : (plan?.plates.length ?? 0) <= 1))) next = PROFILE;
    if (next === PROFILE && !recipeReady) next = FILAMENT;
    setStep(next);
    setAutoAdvanced(true);
  }

  const { t } = useTranslation();
  // Reopen from a clean slate (the reset above predates these states).
  const archiveSourceId = archiveSrcId;
  const [archiveResetNow] = useChanged(JSON.stringify([open, source.kind, archiveSourceId]));
  if (archiveResetNow && open) {
    setArchiveFileId(null);
    setDraftBatchId(null);
    setForcedFor(null);
    setRefusedFor(null);
    setRecipeSearch("");
  }
  // A draft batch keeps the options it was created with; a changed choice needs a new one.
  const [draftResetNow] = useChanged(JSON.stringify([baseChoice, settingOverrides]));
  if (draftResetNow) setDraftBatchId(null);

  // A repeated click is dropped: the buttons hear of the request a tick later.
  const queuing = useRef(false);
  const sending = useRef(false);
  const enqueueRaw = useEnqueue();
  const enqueuePlates = useEnqueuePlates();
  const createBatch = useCreateBatch();
  const dispatchBatch = useDispatchBatch();
  const enqueue = {
    isPending: enqueueRaw.isPending || enqueuePlates.isPending || createBatch.isPending || dispatchBatch.isPending,
  };
  const schedActive = isScheduleSet(sched) || batchChoice.mode !== null;

  /** Every queue submit goes through here so the T4 scheduling fields (and the
   * "new batch" path: create + dispatch instead of a bare enqueue) apply. */
  function submitQueue(body: QueueEnqueueBody, onSuccess: () => void) {
    if (queuing.current) return;
    queuing.current = true;
    const settled = () => {
      queuing.current = false;
    };
    const fields = draftToFields(sched);
    if (batchChoice.mode === "new") {
      const dispatchDraft = (batchId: number) =>
        dispatchBatch.mutateAsync({ batchId, force: body.force }).then(onSuccess, (e) => {
          if (e instanceof ApiError && e.code === "does_not_fit") setRefusedFor(body.recipe_id ?? null);
          toast.error(t("queueSched.batchDraftOnly"));
        });
      if (draftBatchId != null) {
        void dispatchDraft(draftBatchId).finally(settled);
        return;
      }
      const name =
        batchChoice.name.trim() || t("queueSched.defaultBatchName", { date: new Date().toLocaleDateString() });
      createBatch
        .mutateAsync({
          name,
          quantity: batchChoice.quantity,
          file_id: body.file_id ?? null,
          recipe_id: body.recipe_id ?? null,
          ...(body.base ? { base: body.base } : {}),
          ...(body.overrides ? { overrides: body.overrides } : {}),
          printer_id: body.printer_id ?? null,
          plate_targets: body.plate != null ? { [String(body.plate)]: batchChoice.quantity } : {},
          cost_center_id: body.cost_center_id ?? null,
          ams_mapping: body.ams_mapping ?? null,
          options: body.options ?? null,
          ...(body.copies != null ? { copies_per_entry: body.copies } : {}),
          ...fields,
        })
        .then((b) => {
          // Created: a failed dispatch must not let a retry create a 2nd batch.
          setDraftBatchId(b.id);
          return dispatchDraft(b.id);
        })
        .catch(() => undefined)
        .finally(settled);
      return;
    }
    const withBatch = typeof batchChoice.mode === "number" ? { ...fields, batch_id: batchChoice.mode } : fields;
    enqueueRaw.mutate(
      { ...body, ...withBatch },
      {
        onSuccess,
        onSettled: settled,
        onError: (e) => {
          if (e instanceof ApiError && e.code === "does_not_fit") setRefusedFor(body.recipe_id ?? null);
        },
      },
    );
  }
  /** All-plates queue submit: one batch entry per plate, any printer allowed. */
  function submitPlates(extra: Partial<QueueEnqueuePlatesBody>, onSuccess: () => void) {
    if (effectiveFileId == null || queuing.current) return;
    queuing.current = true;
    const { batch_id: _batch, ...fields } = draftToFields(sched);
    const batchFields =
      typeof batchChoice.mode === "number"
        ? { batch_id: batchChoice.mode }
        : batchChoice.mode === "new" && batchChoice.name.trim()
          ? { name: batchChoice.name.trim() }
          : {};
    const plateMaps: Record<string, number[]> = {};
    if (profileMode !== "recipe" && !anyPrinter) {
      plateList.forEach((p, i) => {
        const m = perPlatePlans[i]?.data?.ams_mapping;
        if (m) plateMaps[String(p.index)] = m;
      });
    }
    enqueuePlates.mutate(
      {
        file_id: effectiveFileId,
        plates: plateList.map((p) => p.index),
        printer_id: effectivePrinterId,
        plate_ams_mappings: Object.keys(plateMaps).length > 0 ? plateMaps : undefined,
        cost_center_id: billingOn ? costCenterId : undefined,
        ...fields,
        ...batchFields,
        ...extra,
      },
      {
        onSuccess,
        onSettled: () => {
          queuing.current = false;
        },
        onError: (e) => {
          if (e instanceof ApiError && e.code === "does_not_fit") setRefusedFor(extra.recipe_id ?? null);
        },
      },
    );
  }
  const sendPrint = useSendPrint();
  const auth = useAuth();
  const financeConfig = useFinanceConfig();
  const billingOn = !!financeConfig.data?.billing_enabled;
  const costCenters = useCostCenters({ mine: true });
  // Default to the person's own ("Personal") center -- their private
  // center always exists in `?mine=true` (lazily created server-side) and
  // is the only one with no `owner_user_id`/`group_id` distinction worth
  // showing specially; it's simply the one owned by them.
  if (billingOn && !costCenterSeeded && costCenterId == null && (costCenters.data ?? []).length > 0) {
    const centers = costCenters.data ?? [];
    const personal = centers.find((c) => c.owner_user_id === auth.data?.id) ?? centers[0];
    setCostCenterId(personal.id);
    setCostCenterSeeded(true);
  }
  const printerStatus = usePrinterStatus(effectivePrinterId ?? -1, { enabled: effectivePrinterId != null });
  const trays = (printerStatus.data?.trays ?? []).map((tr) => ({
    slot: tr.slot,
    label: amsSlotLabel(tr.ams_unit, tr.tray ?? tr.slot),
    loaded: isLoadedTray(tr),
  }));

  // Recipe mode has no plan to list printers from, so offer every printer
  // the person may print on.
  const printerList = useMemo(() => (Array.isArray(allPrintersQ.data) ? allPrintersQ.data : []), [allPrintersQ.data]);
  const printerName = printerIdProp != null ? printerList.find((p) => p.id === printerIdProp)?.name : undefined;
  const planPrinters = useMemo(
    () =>
      profileMode === "recipe"
        ? printerList
            .filter((p) => canPrinter?.(p.id, "print") ?? true)
            .map((p) => ({ id: p.id, name: p.name, model: p.model ?? null, idle: true, compatible: true, reason: null as string | null }))
        : plan?.printers ?? [],
    [profileMode, printerList, plan?.printers, canPrinter],
  );

  const pickerPrinters = useMemo(
    () =>
      planPrinters.map((p) => ({
        id: p.id,
        name: p.name,
        disabled: !(p.idle && p.compatible),
        reason: p.reason,
      })),
    [planPrinters],
  );
  const handlePickPrinter = useCallback(
    (id: number, auto: boolean) => {
      if (auto && anyPrinter) return; // never undo an explicit "any printer"
      if (!auto) setTouched(true);
      setAnyPrinter(false);
      setPrinterId(id);
    },
    [anyPrinter],
  );
  const canPickAny = printerIdProp == null && source.kind !== "archive" && pickerPrinters.length > 1;

  const recent = useRecentModelsQuery(source.kind === "pick" && modelQuery.trim().length === 0);
  const debouncedModelQuery = useDebouncedValue(modelQuery, 300);
  const modelSearch = useModelSearchQuery(debouncedModelQuery);
  const searchResults = modelQuery.trim().length > 0 ? modelSearch.data?.items ?? [] : [];

  // Profile step: every recipe, annotated by the backend (the single source
  // of truth) as compatible with the chosen printer or not; incompatible
  // ones render disabled with the reason.
  const recipes = useRecipes(effectivePrinterId ?? undefined);
  const slicerHealth = useSlicerHealth();
  const selectedPrinterModel = planPrinters.find((p) => p.id === effectivePrinterId)?.model ?? null;
  const recipeList = useMemo(() => (Array.isArray(recipes.data) ? recipes.data : []), [recipes.data]);
  const shownRecipes = useMemo(
    () => filterByName(sortPresets(recipeList), debouncedRecipeSearch),
    [recipeList, debouncedRecipeSearch],
  );
  const allRecipesIncompatible = recipeList.length > 0 && recipeList.every((r) => r.compatible === false);
  const selectedRecipe = recipeList.find((r) => r.id === selectedRecipeId) ?? null;
  const recipeActionsDisabled = slicerHealth.data?.ok !== true;
  // Pre-flight bed fit for the chosen recipe. `forcedFor` / `refusedFor` hold
  // the recipe id they apply to, so switching recipe clears both.
  const bedFit = useFileBedFit(
    effectiveFileId,
    { printerId: effectivePrinterId, recipeId: selectedRecipeId, plate: effectivePlate },
    settingsBase === "recipe" && selectedRecipeId != null,
  );
  const tooLarge =
    settingsBase === "recipe" &&
    selectedRecipeId != null &&
    (bedFit.data?.status === "too_large" || refusedFor === selectedRecipeId);
  const forced = tooLarge && forcedFor === selectedRecipeId;
  const fitBlocked = tooLarge && !forced;
  // The printer changed under a chosen recipe that no longer fits it.
  if (selectedRecipe?.compatible === false) setSelectedRecipeId(null);


  const redIn = (p?: PlanOut) => (p?.filaments ?? []).some((f) => f.status === "none" || f.status === "type");
  const hasRed = anyPrinter ? false : allMode ? perPlatePlans.some((q) => redIn(q.data)) : redIn(plan);
  // Several plates or no fixed printer: can only be queued, not sent directly.
  const queueOnly = allMode || anyPrinter;
  // A reprint seeds `printerId` from the archived run before the person
  // ever visits the Send step -- that pre-selected printer can be busy or
  // incompatible by now, and the radio group only disables an OPTION, it
  // never clears a stale selection. Send must stay disabled until the
  // selected printer is actually idle + compatible.
  const selectedPrinter = planPrinters.find((pp) => pp.id === effectivePrinterId) ?? null;
  const selectedPrinterOut = (allPrintersQ.data ?? []).find((pp) => pp.id === effectivePrinterId) ?? null;
  const printerNotReady = selectedPrinter != null && !(selectedPrinter.idle && selectedPrinter.compatible);
  // Slicing needs a recipe only when the recipe is the base; the file's settings stand alone.
  const sliceReady = settingsBase === "file" || selectedRecipeId != null;
  const fileBlock = settingsBase === "file" ? printerBlock(embedded, selectedPrinterOut) : null;
  const sliceBody = sliceFields(settingsBase, selectedRecipeId, settingOverrides);
  const filamentOptions = useFilamentOptions(effectivePrinterId);

  // P7 review/billing plan Task 9: once review or billing applies, the
  // server answers `POST /print/send` with 409 `queue_required` instead of
  // actually sending -- "Send now" becomes "Send next" (front-of-queue
  // enqueue) so the person isn't stuck on a button that always 409s. This
  // is a best-effort client-side hint (`needsReview`); `handleSend` falls
  // back to the same enqueue path if the server disagrees anyway.
  const sendNext = billingOn || needsReview(auth.data, effectivePrinterId);

  const dirty =
    touched ||
    copies !== (initialCopies ?? 1) ||
    modelQuery !== "" ||
    selectedRecipeId != null ||
    batchChoice !== NO_BATCH ||
    JSON.stringify(sched) !== JSON.stringify(EMPTY_SCHEDULE);
  // A direct send prints once: more copies go through the queue.
  const viaQueue = sendNext || schedActive || copies > 1;
  const submitting = sendPrint.isPending || enqueue.isPending;
  // A direct send is refused while the plate/failed hold applies: either the
  // plan already says so, or the send came back 409 with the hold's code.
  const sentHold = sendPrint.variables?.printer_id === effectivePrinterId ? holdOfError(sendPrint.error) : null;
  const printHold = sentHold ?? asPrintHold(plan?.hold);
  const mayConfirmHold = effectivePrinterId != null && canOnPrinter(auth.data, effectivePrinterId, "control");

  // One gate for "Send now" and the hold's "Plate is clear, print now": the
  // server doesn't check the mapping or compatibility, so the confirm must not
  // bypass what the button already enforces. M4: in "Send next" mode this
  // enqueues rather than sending straight to the printer, so `printerNotReady`
  // only blocks a direct send.
  const sendDisabled =
    effectivePrinterId == null ||
    hasRed ||
    (!viaQueue && printerNotReady) ||
    sendPrint.isPending ||
    enqueue.isPending;

  function close() {
    onOpenChange(false);
  }

  function handleSendNext() {
    if (effectiveFileId == null) return;
    submitQueue(
      {
        file_id: effectiveFileId,
        plate: effectivePlate ?? undefined,
        printer_id: effectivePrinterId ?? undefined,
        ams_mapping: anyPrinter ? undefined : plan?.ams_mapping ?? undefined,
        options: { bed_levelling: bedLevelling, flow_cali: flowCali, timelapse },
        front: true,
        cost_center_id: billingOn ? costCenterId : undefined,
        ...(copies > 1 ? { copies } : {}),
      },
      () => {
        close();
        toast.success(
          needsReview(auth.data, effectivePrinterId)
            ? t("printDialog.sentForReview")
            : mayJumpQueue(auth.data)
              ? t("printDialog.queuedNext")
              : t("ownership.queuedBeforeMine"),
        );
        onSent?.();
      },
    );
  }

  function handleSend(plateCleared = false) {
    if (!plan || effectivePrinterId == null || effectiveFileId == null) return;
    if (viaQueue) {
      handleSendNext();
      return;
    }
    if (sending.current) return;
    sending.current = true;
    sendPrint.mutate(
      {
        file_id: effectiveFileId,
        plate: plan.plate ?? undefined,
        printer_id: effectivePrinterId,
        use_ams: plan.use_ams,
        ams_mapping: plan.ams_mapping,
        bed_levelling: bedLevelling,
        flow_cali: flowCali,
        timelapse,
        ...(plateCleared ? { plate_cleared: true } : {}),
      },
      {
        onSuccess: () => {
          close();
          toast.success(t("printDialog.sentToPrinter"));
          onSent?.();
        },
        onSettled: () => {
          sending.current = false;
        },
        onError: (e) => {
          // The client's `sendNext` guess can be wrong (e.g. a group's
          // `requires_review` flag this user's own `Me` doesn't expose) --
          // the server's 409 `queue_required` is authoritative for THAT
          // specific case, so fall back to the same enqueue path rather
          // than leaving the person stuck. Any OTHER 409 (printer busy,
          // disabled, etc.) is a real failure -- surface its own detail
          // below instead of silently enqueueing.
          if (e instanceof ApiError && e.status === 409 && e.detail === "queue_required") {
            handleSendNext();
          }
        },
      },
    );
  }

  // "As sliced" Add to queue: persists the plan's own plate/printer/mapping
  // so the dispatcher can send it unchanged later (state `ready`).
  function handleAddToQueue() {
    if (effectiveFileId == null) return;
    if (allMode) {
      submitPlates({ options: { bed_levelling: bedLevelling, flow_cali: flowCali, timelapse }, ...(copies > 1 ? { copies } : {}) }, queuedPlatesDone);
      return;
    }
    submitQueue(
      {
        file_id: effectiveFileId,
        plate: effectivePlate ?? undefined,
        printer_id: effectivePrinterId ?? undefined,
        ams_mapping: anyPrinter ? undefined : plan?.ams_mapping ?? undefined,
        options: { bed_levelling: bedLevelling, flow_cali: flowCali, timelapse },
        ...(copies > 1 ? { copies } : {}),
      },
      () => {
        close();
        toast.success(t("printDialog.addedToQueue"));
      },
    );
  }

  // Recipe "Slice and send": inserted at the front (`front: true`, state
  // `waiting`) -- the dispatcher slices with the recipe then sends.
  function queuedPlatesDone() {
    close();
    toast.success(t("printDialog.queuedPlates", { count: plateList.length }));
    onSent?.();
  }

  const recipeExtras = () => ({
    options: { bed_levelling: bedLevelling, flow_cali: flowCali, timelapse },
    cost_center_id: billingOn ? costCenterId : undefined,
  });

  function handleSliceAndSend() {
    if (effectiveFileId == null || !sliceReady || fileBlock) return;
    if (allMode) {
      submitPlates(
        { ...sliceBody, ...recipeExtras(), copies, ...(forced ? { force: true } : {}) },
        queuedPlatesDone,
      );
      return;
    }
    submitQueue(
      {
        file_id: effectiveFileId,
        ...sliceBody,
        ...recipeExtras(),
        plate: effectivePlate ?? undefined,
        printer_id: effectivePrinterId ?? undefined,
        copies,
        front: true,
        ...(forced ? { force: true } : {}),
      },
      () => {
        close();
        // Without the right to jump the queue, other people's prints still go first.
        const key = mayJumpQueue(auth.data) ? "printDialog.slicingThenSending" : "ownership.slicingThenQueued";
        toast.success(t(key, { printer: selectedPrinter?.name ?? t("printDialog.printerLower") }));
      },
    );
  }

  // Recipe "Add to queue": appended at the end (`front: false`).
  function handleQueueRecipe() {
    if (effectiveFileId == null || !sliceReady || fileBlock) return;
    if (allMode) {
      submitPlates(
        { ...sliceBody, ...recipeExtras(), copies, ...(forced ? { force: true } : {}) },
        queuedPlatesDone,
      );
      return;
    }
    submitQueue(
      {
        file_id: effectiveFileId,
        ...sliceBody,
        ...recipeExtras(),
        plate: effectivePlate ?? undefined,
        printer_id: effectivePrinterId ?? undefined,
        copies,
        front: false,
        ...(forced ? { force: true } : {}),
      },
      () => {
        close();
        toast.success(t("printDialog.addedToQueue"));
      },
    );
  }

  const filePath = filePlatesQ.data?.rel_path ?? slicedFiles.files.find((f) => f.id === effectiveFileId)?.rel_path ?? "";
  const fileBaseName = filePath.split("/").pop() || t("printSettings.thisFile");

  // The recipe list (shared by the panel's Recipe segment and the plain picker
  // a file without embedded settings gets).
  const recipePickerItems = (
    <>
      {!effectiveIsSliced && !formatUnknown && recipeList.length > 1 ? (
        <Input
          type="search"
          aria-label={t("printDialog.searchRecipes")}
          placeholder={t("printDialog.searchRecipes")}
          value={recipeSearch}
          onChange={(e) => setRecipeSearch(e.target.value)}
        />
      ) : null}
      {!effectiveIsSliced && !formatUnknown && shownRecipes.map((r) => (
        <div key={r.id} className="flex items-center gap-2">
          <RadioGroupItem
            value={String(r.id)}
            id={`print-dialog-profile-recipe-${r.id}`}
            disabled={r.compatible === false}
          />
          <Label htmlFor={`print-dialog-profile-recipe-${r.id}`} className="block min-w-0 font-normal leading-snug wrap-anywhere">
            {r.name}
            <RecipeProcessLine recipe={r} embedded={embedded} />
          </Label>
          {r.compatible === false && r.incompatible_reason ? (
            <span className="text-xs text-muted-foreground">{r.incompatible_reason}</span>
          ) : null}
        </div>
      ))}
      {profileMode === "recipe" && !effectiveIsSliced && !formatUnknown && (recipeList.length === 0 || allRecipesIncompatible) && !recipes.isLoading ? (
        <p className="text-sm text-muted-foreground">
          {recipeList.length === 0
            ? t("printDialog.noRecipes")
            : t("printDialog.noRecipesFit", { printer: selectedPrinterModel ?? t("printDialog.thisPrinter") })}{" "}
          <Link to="/inventory/profiles" className="underline">
            {t("printDialog.createRecipe")}
          </Link>
          .
        </p>
      ) : null}
    </>
  );
  const forceBox = (
    <div className="flex items-center gap-2">
      <input
        id="print-dialog-force"
        type="checkbox"
        checked={forced}
        onChange={(e) => setForcedFor(e.target.checked ? selectedRecipeId : null)}
      />
      <Label htmlFor="print-dialog-force" className="text-xs font-normal">
        {t("bedFit.slicePart")}
      </Label>
    </div>
  );

  const pauseSourcePlates = (profileMode === "recipe" ? filePlatesQ.data?.plates : plan?.plates) ?? [];

  const footerPlate = plan?.plates.find((p) => p.index === effectivePlate) ?? plan?.plates[0];

  return (
    <FormDialog open={open} onOpenChange={onOpenChange} dirty={dirty} busy={submitting} className="flex max-h-[85vh] sm:max-w-3xl flex-col gap-0 overflow-hidden p-0">
        <DialogHeader className="border-b border-border px-5 py-3">
          <DialogTitle>{printerIdProp != null ? t("printDialog.printOn", { printer: printerName ?? t("printDialog.printerLower") }) : t("printDialog.print")}</DialogTitle>
        </DialogHeader>
        <div className="flex min-h-0 flex-1 gap-4 overflow-y-auto p-5">
          <Rail step={step} onStep={setStep} />
          <div className="min-w-0 flex-1 space-y-4">
            {planError ? (
              <p role="alert" className="text-sm text-destructive">
                {planError instanceof Error ? planError.message : t("printDialog.planError")}
              </p>
            ) : null}

            {step === SOURCE ? (
              <div className="space-y-3">
                {source.kind === "pick" && pickedModelId == null ? (
                  <div className="space-y-2">
                    <Label htmlFor="print-dialog-model-search">{t("printDialog.findModel")}</Label>
                    <Input
                      id="print-dialog-model-search"
                      value={modelQuery}
                      onChange={(e) => setModelQuery(e.target.value)}
                      placeholder={t("printDialog.searchModels")}
                    />
                    <p className="text-xs text-muted-foreground">
                      {modelQuery.trim().length === 0
                        ? t("printDialog.pickModelHint")
                        : ""}
                      {slicerConfigured
                        ? t("printDialog.slicedDirect")
                        : t("printDialog.onlySliced")}
                    </p>
                    {modelQuery.trim().length === 0 ? (
                      <p className="label-caps text-muted-foreground">{t("printDialog.recentModels")}</p>
                    ) : null}
                    <ul className="divide-y divide-border">
                      {(modelQuery.trim().length === 0 ? recent.data?.items ?? [] : searchResults).map((m) => (
                        <li key={m.id}>
                          <button
                            type="button"
                            aria-current={pickedModelId === m.id ? "true" : undefined}
                            className={cn("w-full rounded-md px-2 py-2 text-left text-sm transition-colors hover:bg-muted", pickedModelId === m.id && "bg-accent font-medium")}
                            onClick={() => { setTouched(true); setPickedModelId(m.id); }}
                          >
                            {m.name}
                          </button>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : (
                  <>
                    <ul className="divide-y divide-border">
                      {slicedFiles.files.map((f) => (
                        <li key={f.id}>
                          <button
                            type="button"
                            aria-current={effectiveFileId === f.id ? "true" : undefined}
                            className={cn("w-full rounded-md px-2 py-2 text-left text-sm transition-colors hover:bg-muted", effectiveFileId === f.id && "bg-accent font-medium")}
                            onClick={() => { setTouched(true); setPickedFileId(f.id); }}
                          >
                            {f.rel_path}
                          </button>
                        </li>
                      ))}
                    </ul>
                    {gcodeFiles.aiOnly ? (
                      <p className="text-sm text-muted-foreground" data-testid="only-ai-sliced">
                        {t("printDialog.onlyAiSliced")}
                      </p>
                    ) : null}
                    {modelIdForFiles != null &&
                    !(gcodeFiles.aiOnly && profileMode !== "recipe") &&
                    !gcodeFiles.isLoading &&
                    !sourceFiles.isLoading &&
                    slicedFiles.files.length === 0 ? (
                      <p className="text-sm text-muted-foreground" data-testid="no-printable-files">
                        {profileMode === "recipe"
                          ? t("printDialog.noSliceable")
                          : slicerConfigured
                            ? t("printDialog.noSlicedNoSliceable")
                            : t("printDialog.noSlicedNoSidecar")}
                      </p>
                    ) : null}
                  </>
                )}
              </div>
            ) : null}

            {step === PLATE && profileMode === "recipe" ? (
              recipePlates.length >= 2 ? (
                <PlatePicker
                  blobHash={blobHash}
                  plates={recipePlates}
                  value={allMode ? null : plate}
                  allowAll
                  queueAll
                  onChange={(next) => { setTouched(true); setPlate(next); setAllPlates(next == null); }}
                />
              ) : (
                <p className="text-sm text-muted-foreground">{t("printDialog.mappedAfterSlicing")}</p>
              )
            ) : step === PLATE ? (
              <PlatePicker
                blobHash={blobHash}
                plates={plan?.plates ?? []}
                value={allMode ? null : effectivePlate}
                allowAll={(plan?.plates.length ?? 0) >= 2}
                queueAll
                onChange={(next) => { setTouched(true); setPlate(next); setAllPlates(next == null); }}
                preview={false}
              />
            ) : null}

            {step === PROFILE ? (
              embedded ? (
                <div className="space-y-4">
                  <PrintSettingsPanel
                    fileName={fileBaseName}
                    fileId={effectiveFileId ?? null}
                    base={settingsBase}
                    available={{
                      file: !effectiveIsSliced,
                      recipe: !effectiveIsSliced || (source.kind !== "file" && source.kind !== "archive" && slicerConfigured && sourceFiles.files.length > 0),
                      sliced: effectiveIsSliced || (source.kind !== "file" && source.kind !== "archive" && !sliceOnly && gcodeFiles.files.length > 0),
                    }}
                    onBase={(b) => {
                      setTouched(true);
                      if (b === "sliced") {
                        setProfileMode("as-sliced");
                        setSelectedRecipeId(null);
                      } else {
                        setProfileMode("recipe");
                        setBaseChoice(b);
                      }
                    }}
                    embedded={embedded}
                    recipe={selectedRecipe}
                    overrides={settingOverrides}
                    onOverrides={(next) => { setTouched(true); setSettingOverrides(next); }}
                    printerName={selectedPrinterOut?.name ?? null}
                    printerBlock={fileBlock}
                    filamentOptions={filamentOptions}
                    printerId={effectivePrinterId}
                    recipes={sortPresets(recipeList).map((r) => ({
                      id: r.id,
                      label: r.compatible === false && r.incompatible_reason ? `${r.name} (${r.incompatible_reason})` : r.name,
                      disabled: r.compatible === false,
                    }))}
                    recipeId={selectedRecipeId}
                    onRecipe={(id) => { setTouched(true); setSelectedRecipeId(id); }}
                  />
                  {settingsBase === "recipe" ? <BedFitChip fit={bedFit.data} /> : null}
                  {tooLarge ? forceBox : null}
                </div>
              ) : (
                <RadioGroup
                  value={profileMode === "recipe" && selectedRecipeId != null ? String(selectedRecipeId) : "as-sliced"}
                  onValueChange={(v) => {
                    if (v === "as-sliced") {
                      setProfileMode("as-sliced");
                      setSelectedRecipeId(null);
                    } else {
                      setProfileMode("recipe");
                      setSelectedRecipeId(Number(v));
                    }
                  }}
                >
                  {sliceOnly ? (
                    <p className="text-sm text-muted-foreground">
                      {t("printDialog.notSlicedYet")}
                    </p>
                  ) : (
                    <div className="flex items-center gap-2">
                      <RadioGroupItem value="as-sliced" id="print-dialog-profile-as-sliced" />
                      <Label htmlFor="print-dialog-profile-as-sliced" className="font-normal">
                        {t("printDialog.asSliced")}
                      </Label>
                    </div>
                  )}
                  {recipePickerItems}
                  {profileMode === "recipe" && !effectiveIsSliced ? <BedFitChip fit={bedFit.data} /> : null}
                  {tooLarge ? forceBox : null}
                </RadioGroup>
              )
            ) : null}

            {step === FILAMENT && profileMode === "recipe" ? (
              <p className="text-sm text-muted-foreground">{t("printDialog.mappedAfterSlicing")}</p>
            ) : step === FILAMENT && anyPrinter ? (
              <p className="text-sm text-muted-foreground">{t("printDialog.mappedOnAssign")}</p>
            ) : step === FILAMENT && allMode ? (
              <div className="space-y-2">
                {plateList.map((p, i) => (
                  <details key={p.index} className="rounded-[6px] border border-border p-2" open={plateList.length <= 3}>
                    <summary className="cursor-pointer text-sm font-medium">{t("printDialog.plateFilaments", { n: p.index })}</summary>
                    <div className="mt-2 space-y-2">
                      {(perPlatePlans[i]?.data?.filaments ?? []).map((f) => (
                        <FilamentRow
                          key={f.filament_id}
                          filament={f}
                          trays={trays}
                          onOverride={(filamentId, tray) =>
                            { setTouched(true); setOverrides((prev) => ({ ...prev, [filamentId]: tray })); }
                          }
                        />
                      ))}
                    </div>
                  </details>
                ))}
              </div>
            ) : step === FILAMENT ? (
              <div className="space-y-2">
                {(plan?.filaments ?? []).map((f) => (
                  <FilamentRow
                    key={f.filament_id}
                    filament={f}
                    trays={trays}
                    onOverride={(filamentId, tray) =>
                      { setTouched(true); setOverrides((prev) => ({ ...prev, [filamentId]: tray })); }
                    }
                  />
                ))}
                {(plan?.filaments ?? []).length === 0 ? (
                  <p className="text-sm text-muted-foreground">{t("printDialog.noFilamentNeeds")}</p>
                ) : null}
              </div>
            ) : null}

            {step === SEND ? (
              <div className="space-y-4">
                <PauseWarning plates={pauseSourcePlates} plate={allMode ? null : effectivePlate} />
                <PrinterPicker
                  idPrefix="print-dialog-printer"
                  value={effectivePrinterId}
                  printers={pickerPrinters}
                  onChange={handlePickPrinter}
                  anyOption={canPickAny ? { selected: anyPrinter, onSelect: () => { setTouched(true); setAnyPrinter(true); } } : undefined}
                />
                <div className="space-y-2">
                  <label className="flex items-center gap-2 text-sm">
                    <Checkbox checked={bedLevelling} onCheckedChange={(v) => { setTouched(true); setBedLevelling(v === true); }} />
                    {t("printDialog.bedLevelling")}
                  </label>
                  <label className="flex items-center gap-2 text-sm">
                    <Checkbox checked={flowCali} onCheckedChange={(v) => { setTouched(true); setFlowCali(v === true); }} />
                    {t("printDialog.flowCalibration")}
                  </label>
                  <label className="flex items-center gap-2 text-sm">
                    <Checkbox checked={timelapse} onCheckedChange={(v) => { setTouched(true); setTimelapse(v === true); }} />
                    {t("printDialog.timelapse")}
                  </label>
                </div>
                {billingOn ? (
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor="print-dialog-cost-center">{t("printDialog.costCenter")}</Label>
                    <Select
                      value={costCenterId != null ? String(costCenterId) : ""}
                      onValueChange={(v) => { setTouched(true); setCostCenterId(Number(v)); }}
                      aria-label={t("printDialog.costCenter")}
                    >
                      <SelectTrigger id="print-dialog-cost-center" className="w-64">
                        <SelectValue placeholder={t("printDialog.chooseCostCenter")} />
                      </SelectTrigger>
                      <SelectContent>
                        {(costCenters.data ?? []).map((c) => (
                          <SelectItem key={c.id} value={String(c.id)}>
                            {c.owner_user_id === auth.data?.id ? t("printDialog.personal") : c.name}
                            {c.available != null ? ` — ${t("printDialog.available", { amount: formatCost(c.available) })}` : ""}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                ) : null}
                <SchedulingSection
                  open={schedOpen}
                  onOpenChange={setSchedOpen}
                  draft={sched}
                  onChange={setSched}
                  batch={batchChoice}
                  onBatchChange={setBatchChoice}
                  printer={selectedPrinterOut}
                />
                {(plan?.warnings ?? []).length > 0 ? (
                  <ul className="space-y-1">
                    {plan!.warnings.map((w, i) => (
                      <li key={i} className="text-sm text-warning">
                        {w}
                      </li>
                    ))}
                  </ul>
                ) : null}
                {printHold && !viaQueue && !queueOnly && profileMode !== "recipe" ? (
                  <div role="alert" className="space-y-2 rounded-md border border-warning/50 p-3 text-sm">
                    <p>{t(`printHold.${printHold}`)}</p>
                    {mayConfirmHold ? (
                      <div className="flex gap-2">
                        <Button type="button" size="sm" disabled={sendDisabled} onClick={() => handleSend(true)}>
                          {t("printHold.printNow")}
                        </Button>
                        <Button type="button" size="sm" variant="outline" onClick={close}>
                          {t("printHold.cancel")}
                        </Button>
                      </div>
                    ) : (
                      <p className="text-muted-foreground">{t("printHold.needsControl")}</p>
                    )}
                  </div>
                ) : null}
                {sendPrint.isError &&
                !sentHold &&
                !(
                  sendPrint.error instanceof ApiError &&
                  sendPrint.error.status === 409 &&
                  sendPrint.error.detail === "queue_required"
                ) ? (
                  <p role="alert" className="text-sm text-destructive">
                    {/* I3: a non-queue_required failure (printer busy,
                        disabled, etc.) surfaces the server's own detail
                        instead of a generic message. */}
                    {sendPrint.error instanceof ApiError
                      ? sendPrint.error.detail
                      : t("printDialog.couldNotSend")}
                  </p>
                ) : null}
                {profileMode === "recipe" || initialCopies != null ? (
                  <div className="flex items-center gap-2">
                    <Label htmlFor="print-dialog-copies" className="font-normal">
                      {t("printDialog.copies")}
                    </Label>
                    <Input
                      id="print-dialog-copies"
                      type="number"
                      min={1}
                      max={50}
                      className="w-20"
                      value={copies}
                      onChange={(e) => setCopies(Math.min(50, Math.max(1, Number(e.target.value) || 1)))}
                    />
                  </div>
                ) : null}
                <div className="flex gap-2">
                  {profileMode === "recipe" ? (
                    <>
                      <Button
                        type="button"
                        onClick={handleSliceAndSend}
                        disabled={recipeActionsDisabled || fitBlocked || !sliceReady || !!fileBlock || effectiveFileId == null || enqueue.isPending}
                        title={
                          recipeActionsDisabled
                            ? t("printDialog.sidecarUnavailable")
                            : !sliceReady
                              ? t("printDialog.chooseRecipeHint")
                              : undefined
                        }
                      >
                        {t("printDialog.sliceAndSend")}
                      </Button>
                      {/* M6: "Add to queue" only queues the recipe for the
                          dispatcher to slice later -- it doesn't call the
                          sidecar itself, so a down sidecar shouldn't block it. */}
                      <Button
                        type="button"
                        variant="outline"
                        onClick={handleQueueRecipe}
                        disabled={fitBlocked || !sliceReady || !!fileBlock || effectiveFileId == null || enqueue.isPending}
                      >
                        {t("printDialog.addToQueue")}
                      </Button>
                    </>
                  ) : (
                    <>
                      {queueOnly ? (
                        effectiveFileId != null ? (
                          <Button type="button" onClick={handleAddToQueue} disabled={enqueue.isPending}>
                            {t("printDialog.addToQueue")}
                          </Button>
                        ) : null
                      ) : (
                      <div className="flex flex-col gap-1">
                        <Button
                          type="button"
                          onClick={() => handleSend()}
                          disabled={sendDisabled}
                        >
                          {sendPrint.isPending || enqueue.isPending
                            ? t("printDialog.sending")
                            : viaQueue
                              ? mayJumpQueue(auth.data)
                                ? t("printDialog.sendNext")
                                : t("ownership.queueBeforeMine")
                              : t("printDialog.sendNow")}
                        </Button>
                        {sendNext ? (
                          <span className="text-xs text-muted-foreground">
                            {needsReview(auth.data, effectivePrinterId)
                              ? t("printDialog.needsReview")
                              : t("printDialog.billedTo", {
                                  name:
                                    (costCenters.data ?? []).find((c) => c.id === costCenterId)?.owner_user_id ===
                                    auth.data?.id
                                      ? t("printDialog.personal")
                                      : (costCenters.data ?? []).find((c) => c.id === costCenterId)?.name ?? t("printDialog.costCenterLower"),
                                })}
                          </span>
                        ) : null}
                      </div>
                      )}
                      {!queueOnly && effectiveFileId != null ? (
                        <Button type="button" variant="outline" onClick={handleAddToQueue} disabled={enqueue.isPending}>
                          {t("printDialog.addToQueue")}
                        </Button>
                      ) : null}
                    </>
                  )}
                </div>
              </div>
            ) : null}
          </div>
        </div>
        <div className="flex items-center justify-between border-t border-border px-5 py-3">
          {profileMode === "recipe" ? (
            <p className="truncate rounded-md bg-muted px-2 py-1 text-sm text-foreground/80">
              {settingsBase === "file" ? t("printSettings.base.file") : selectedRecipe?.name ?? t("printDialog.recipe")}
            </p>
          ) : (
            <SpecRow
              items={[
                footerPlate?.prediction_s != null ? { label: humanizeDuration(footerPlate.prediction_s) } : null,
                footerPlate?.weight_g != null ? { label: `${Math.round(footerPlate.weight_g)} g` } : null,
                plan?.est_cost != null ? { label: formatCost(plan.est_cost) } : null,
              ]}
            />
          )}
          <div className="flex gap-2">
            <Button type="button" variant="outline" disabled={step === SOURCE} onClick={() => setStep((s) => Math.max(SOURCE, s - 1))}>
              {t("printDialog.back")}
            </Button>
            {step < SEND ? (
              <Button type="button" disabled={step === PROFILE && (fitBlocked || !!fileBlock)} onClick={() => setStep((s) => Math.min(SEND, s + 1))}>
                {t("printDialog.next")}
              </Button>
            ) : null}
          </div>
        </div>
    </FormDialog>
  );
}

/** Mounts the body only while open (plus the close animation), so closed
 * per-card instances run no queries and always reopen from a clean state. */
export function PrintDialog(props: React.ComponentProps<typeof PrintDialogBody>) {
  const [mounted, session] = useMountedWhileOpen(props.open);
  return mounted ? <PrintDialogBody key={session} {...props} /> : null;
}

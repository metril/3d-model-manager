/**
 * "Slice" dialog: pick a recipe (same list `PrintDialog`'s Profile step
 * uses), optionally a plate, and start a slice-only job
 * (`POST /files/{id}/slice`). Progress then follows in a toast
 * (`SliceJobsHost`); nothing is queued or sent to a printer.
 */
import { useCallback, useMemo, useState } from "react";
import type { SettingOverrides, SourceMeta } from "@/api/types";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { usePipelines, useRunPipeline } from "@/api/pipelines";
import { usePrinters } from "@/api/printers";
import { useBedFit, useFilePlates, useRecipes, useSlicerHealth, useStartSlice } from "@/api/slicing";
import { PlatePicker } from "@/components/print/PlatePicker";
import { selectablePlates } from "@/components/viewer/plates";
import { BedFitChip } from "@/components/slice/BedFitChip";
import { PrinterPicker } from "@/components/slice/PrinterPicker";
import { PrintSettingsPanel } from "@/components/print/PrintSettingsPanel";
import { printerBlock, sliceFields, type SettingsBase } from "@/components/print/printSettings";
import { useFilamentOptions } from "@/components/print/useFilamentOptions";
import { RecipeProcessLine } from "@/components/slice/RecipeProcess";
import { trackSlice } from "@/components/slice/sliceTracker";
import { Button } from "@/components/ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { useDebouncedValue } from "@/lib/format";
import { useMountedWhileOpen } from "@/lib/useMountedWhileOpen";
import { filterByName, sortPresets } from "@/lib/presetList";

function SliceDialogBody({
  open,
  onOpenChange,
  file,
  modelSlug,
  initialPlate,
  queueOnly = false,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  file: { id: number; rel_path: string; source_meta?: SourceMeta | null };
  /** Seeds the plate pick (e.g. the plate selected in the model viewer). */
  initialPlate?: number | null;
  /** Offers only the pipelines that end in the queue, for someone who can't
   * slice this model on its own. */
  queueOnly?: boolean;
  /** Enables the pre-flight bed-fit check once a printer is chosen. */
  modelSlug?: string;
}) {
  const [printerId, setPrinterId] = useState<number | null>(null);
  const { t } = useTranslation();
  const [force, setForce] = useState(false);
  // Set when the server refused with `does_not_fit` though the chip had no
  // verdict; keyed to the selection so changing it clears the flag.
  const [serverRefused, setServerRefused] = useState<string | null>(null);
  const recipes = useRecipes(printerId ?? undefined);
  const printersQ = usePrinters();
  const health = useSlicerHealth();
  const start = useStartSlice();
  const pipelines = usePipelines();
  const runPipeline = useRunPipeline();
  const [mode, setMode] = useState<"recipe" | "pipeline">("recipe");
  const [pipelineId, setPipelineId] = useState<number | null>(null);
  const [recipeId, setRecipeId] = useState<number | null>(null);
  const [baseChoice, setBaseChoice] = useState<"file" | "recipe" | null>(null);
  const [settingOverrides, setSettingOverrides] = useState<SettingOverrides>({});
  const [plate, setPlate] = useState<number | null>(initialPlate ?? null);
  const [plateSeedSig, setPlateSeedSig] = useState(`${open}|${initialPlate ?? ""}`);
  if (plateSeedSig !== `${open}|${initialPlate ?? ""}`) {
    setPlateSeedSig(`${open}|${initialPlate ?? ""}`);
    if (open) setPlate(initialPlate ?? null);
  }
  const filePlatesQ = useFilePlates(file.id, open);
  const plates = selectablePlates(filePlatesQ.data?.plates);
  const embedded = filePlatesQ.data?.embedded ?? null;
  const settingsBase: SettingsBase = embedded && baseChoice !== "recipe" ? "file" : "recipe";
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebouncedValue(search, 250);

  const allRecipes = useMemo(() => (Array.isArray(recipes.data) ? recipes.data : []), [recipes.data]);
  // The chosen printer's own recipes float to the top; search narrows by name.
  const list = useMemo(() => filterByName(sortPresets(allRecipes), debouncedSearch), [allRecipes, debouncedSearch]);
  const printerOptions = useMemo(
    () => (Array.isArray(printersQ.data) ? printersQ.data : []).map((p) => ({ id: p.id, name: p.name })),
    [printersQ.data],
  );
  const pickPrinter = useCallback((id: number) => setPrinterId(id), []);
  const printerOut = (Array.isArray(printersQ.data) ? printersQ.data : []).find((p) => p.id === printerId) ?? null;
  const filamentOptions = useFilamentOptions(printerId);

  // Default the recipe from the chosen printer: its first compatible recipe.
  if (printerId != null && recipeId == null) {
    const first = sortPresets(allRecipes).find((r) => r.compatible === true);
    if (first) setRecipeId(first.id);
  }
  // A printer change can make the chosen recipe incompatible: drop it so the
  // default above re-picks a compatible one.
  if (printerId != null && recipeId != null && allRecipes.find((r) => r.id === recipeId)?.compatible === false) {
    setRecipeId(null);
  }
  const allPipelines = Array.isArray(pipelines.data) ? pipelines.data : [];
  const pipelineList = queueOnly ? allPipelines.filter((p) => p.steps.some((s) => s.kind === "queue")) : allPipelines;
  const pipelineMode = queueOnly || (mode === "pipeline" && pipelineList.length > 0);
  const fitRecipeId = pipelineMode
    ? (pipelineList.find((p) => p.id === pipelineId)?.recipe_id ?? null)
    : recipeId;
  const sliceRecipeId = settingsBase === "recipe" ? recipeId : null;
  const bedFit = useBedFit(modelSlug, file.id, { printerId, recipeId: pipelineMode ? fitRecipeId : sliceRecipeId, plate });
  const selectionKey = `${pipelineMode ? "p" : "r"}${pipelineMode ? pipelineId : recipeId}`;
  const tooLarge = bedFit.data?.status === "too_large" || serverRefused === selectionKey;
  const blocked = tooLarge && !force;
  const plateN = plate;
  const slicerDown = health.data != null && health.data.ok !== true;
  const name = file.rel_path.split("/").pop() ?? file.rel_path;

  const sliceReady = settingsBase === "file" || recipeId != null;
  const fileBlock = !pipelineMode && settingsBase === "file" ? printerBlock(embedded, printerOut) : null;
  const selectedRecipe = allRecipes.find((r) => r.id === recipeId) ?? null;

  function submitPipeline() {
    if (pipelineId == null) return;
    runPipeline.mutate(
      { id: pipelineId, fileId: file.id, plate: plateN, force: force && tooLarge },
      {
        onSuccess: (run) => {
          if (run.kind === "slice" && run.slice_job) {
            trackSlice({ id: run.slice_job.id, fileName: name });
          } else {
            toast.success(t("sliceDialog.queued", { name }));
          }
          onOpenChange(false);
        },
        onError: (e) => {
          if (e instanceof ApiError && e.code === "does_not_fit") setServerRefused(selectionKey);
          toast.error(e instanceof ApiError ? e.detail : t("sliceDialog.pipelineError"));
        },
      },
    );
  }

  function submit() {
    if (pipelineMode) return submitPipeline();
    if (!sliceReady || fileBlock) return;
    const { recipe_id, ...fields } = sliceFields(settingsBase, recipeId, settingOverrides);
    start.mutate(
      { fileId: file.id, recipeId: recipe_id, printerId, plate: plateN, force: force && tooLarge, ...fields },
      {
        onSuccess: (job) => {
          trackSlice({ id: job.id, fileName: name });
          onOpenChange(false);
        },
        onError: (e) => {
          if (e instanceof ApiError && e.code === "does_not_fit") setServerRefused(selectionKey);
          toast.error(e instanceof ApiError ? e.detail : t("sliceDialog.sliceError"));
        },
      },
    );
  }

  const recipeNode =
    recipes.isLoading && allRecipes.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("sliceDialog.loading")}</p>
      ) : allRecipes.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {t("sliceDialog.noRecipes")}{" "}
          <Link to="/inventory/profiles" className="underline">
            {t("sliceDialog.createRecipe")}
          </Link>
          .
        </p>
      ) : (
        <div className="grid gap-2">
          <Input
            type="search"
            aria-label={t("sliceDialog.search")}
            placeholder={t("sliceDialog.search")}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          {list.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("sliceDialog.noMatch", { query: debouncedSearch.trim() })}</p>
          ) : (
            <RadioGroup value={recipeId != null ? String(recipeId) : ""} onValueChange={(v) => setRecipeId(Number(v))}>
              {list.map((r) => (
                <div key={r.id} className="flex items-center gap-2">
                  <RadioGroupItem value={String(r.id)} id={`slice-recipe-${r.id}`} disabled={r.compatible === false} />
                  <Label htmlFor={`slice-recipe-${r.id}`} className="block min-w-0 font-normal leading-snug wrap-anywhere">
                    {r.name}
                    {r.compatible === false && r.incompatible_reason ? (
                      <span className="ml-1 text-xs text-muted-foreground">({r.incompatible_reason})</span>
                    ) : null}
                    <RecipeProcessLine recipe={r} embedded={embedded} />
                  </Label>
                </div>
              ))}
            </RadioGroup>
          )}
        </div>
      );

  return (
    <FormDialog
      className="max-h-[calc(100dvh-2rem)] overflow-y-auto"
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) {
          setMode("recipe");
          setPipelineId(null);
          setRecipeId(null);
          setBaseChoice(null);
          setSettingOverrides({});
          setPlate(null);
          setSearch("");
          setPrinterId(null);
          setForce(false);
          setServerRefused(null);
        }
      }}
      dirty={mode !== "recipe" || pipelineId !== null || recipeId !== null || plate !== null || printerId !== null || baseChoice !== null || Object.keys(settingOverrides).length > 0}
      busy={start.isPending || runPipeline.isPending}
    >
      <DialogHeader>
        <DialogTitle className="pr-8 leading-snug wrap-anywhere">{t(queueOnly ? "sliceDialog.queueTitle" : "sliceDialog.title", { name })}</DialogTitle>
        <DialogDescription>
          {t(queueOnly ? "sliceDialog.queueDescription" : "sliceDialog.description")}
        </DialogDescription>
      </DialogHeader>
      {!queueOnly && pipelineList.length > 0 ? (
        <div className="flex gap-1">
          <Button
            type="button"
            size="sm"
            variant={pipelineMode ? "ghost" : "secondary"}
            aria-pressed={!pipelineMode}
            onClick={() => setMode("recipe")}
          >
            {t("sliceDialog.recipe")}
          </Button>
          <Button
            type="button"
            size="sm"
            variant={pipelineMode ? "secondary" : "ghost"}
            aria-pressed={pipelineMode}
            onClick={() => setMode("pipeline")}
          >
            {t("sliceDialog.pipeline")}
          </Button>
        </div>
      ) : null}
      {pipelineMode ? (
        <RadioGroup
          value={pipelineId != null ? String(pipelineId) : ""}
          onValueChange={(v) => setPipelineId(Number(v))}
        >
          {pipelineList.map((p) => (
            <div key={p.id} className="flex items-start gap-2">
              <RadioGroupItem value={String(p.id)} id={`slice-pipeline-${p.id}`} className="mt-0.5" />
              <Label htmlFor={`slice-pipeline-${p.id}`} className="flex flex-col items-start gap-0 font-normal">
                <span>{p.name}</span>
                <span className="text-xs text-muted-foreground">
                  {p.recipe_name ?? t("sliceDialog.recipeFallback")}
                  {p.steps.length > 0 ? ` · ${p.steps.map((s) => s.kind).join(" → ")}` : ""}
                </span>
              </Label>
            </div>
          ))}
        </RadioGroup>
      ) : embedded ? (
        <PrintSettingsPanel
          fileName={name}
          fileId={file.id}
          base={settingsBase}
          available={{ file: true, recipe: true, sliced: false }}
          onBase={(b) => setBaseChoice(b === "recipe" ? "recipe" : "file")}
          embedded={embedded}
          recipe={selectedRecipe}
          overrides={settingOverrides}
          onOverrides={setSettingOverrides}
          printerName={printerOut?.name ?? null}
          printerBlock={fileBlock}
          filamentOptions={filamentOptions}
          printerId={printerId}
          recipes={sortPresets(allRecipes).map((r) => ({
            id: r.id,
            label: r.compatible === false && r.incompatible_reason ? `${r.name} (${r.incompatible_reason})` : r.name,
            disabled: r.compatible === false,
          }))}
          recipeId={recipeId}
          onRecipe={setRecipeId}
        />
      ) : (
        recipeNode
      )}
      {!queueOnly && printerOptions.length > 0 ? (
        <div className="grid gap-1.5">
          <Label>{t("sliceDialog.printer")}</Label>
          <PrinterPicker printers={printerOptions} value={printerId} onChange={pickPrinter} idPrefix="slice-printer" />
        </div>
      ) : null}
      <BedFitChip fit={bedFit.data} />
      {tooLarge ? (
        <div className="flex items-center gap-2">
          <input id="slice-force" type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
          <Label htmlFor="slice-force" className="text-xs font-normal">
            {t("bedFit.slicePart")}
          </Label>
        </div>
      ) : null}
      {plates.length >= 2 ? (
        <div className="grid grid-cols-1 gap-1.5">
          <Label>{t("sliceDialog.plate")}</Label>
          <PlatePicker
            blobHash={filePlatesQ.data?.blob_hash}
            plates={plates}
            value={plate}
            onChange={setPlate}
            allowAll
            source={file.source_meta}
          />
        </div>
      ) : null}
      {slicerDown ? (
        <p role="alert" className="text-sm text-destructive">
          {t("sliceDialog.slicerDown")}
          {health.data?.error ? `: ${health.data.error}` : ""}.
        </p>
      ) : null}
      <DialogFooter showCloseButton>
        <Button
          type="button"
          disabled={
            (pipelineMode ? pipelineId == null : !sliceReady || !!fileBlock) ||
            start.isPending ||
            runPipeline.isPending ||
            slicerDown ||
            blocked
          }
          onClick={submit}
        >
          {queueOnly ? t("sliceDialog.addToQueue") : pipelineMode ? t("sliceDialog.runPipeline") : t("sliceDialog.slice")}
        </Button>
      </DialogFooter>
    </FormDialog>
  );
}

/** Mounts the body only while open (plus the close animation), so closed
 * per-card instances run no queries and always reopen from a clean state. */
export function SliceDialog(props: React.ComponentProps<typeof SliceDialogBody>) {
  const [mounted, session] = useMountedWhileOpen(props.open);
  return mounted ? <SliceDialogBody key={session} {...props} /> : null;
}

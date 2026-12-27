/**
 * Create/edit page for a print recipe (P6 Task 9): a named bundle of
 * printer/process/filament profiles + a bed type + dispatch options that
 * `QueuePage`/`PrintDialog` can hand to the slicer/dispatcher in one pick.
 * Mirrors `SpoolForm.tsx`'s controlled-dialog shape.
 *
 * Picking a printer profile filters the process/filament selects to that
 * profile's `printer_model` (profiles with no `printer_model` are treated
 * as universal). The bed type select's options come from the printer
 * profile's own `data.curr_bed_type` list (Bambu Studio's printer preset
 * field) -- falling back to the single value "Textured PEI Plate" when a
 * profile doesn't carry one. `n` only applies (and is required >=1) for
 * fanout "first_n".
 */
import { useTranslation } from "react-i18next";
import { memo, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";

import { ApiError } from "@/api/client";
import { usePrinters, usePrinterStatus } from "@/api/printers";
import { useProfiles, useSaveRecipe } from "@/api/slicing";
import type { Fanout, PlanOptions, PrintRecipe, PrintRecipeIn, SlicerProfile } from "@/api/types";
import { useOnOpen } from "@/hooks/useOnOpen";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { canEditItem, readOnlyText } from "@/lib/permissions";
import { EditorGrid, EditorPage } from "@/components/ui/editor-page";
import { Input } from "@/components/ui/input";
import { SettingsCard } from "@/components/ui/settings-card";
import { SettingsRow } from "@/components/ui/settings-row";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { DEFAULT_NOZZLE, modelKey, scopeMismatchReason } from "@/lib/profileScope";

const FALLBACK_BED_TYPES = ["Textured PEI Plate"];
const FILAMENT_SLOTS = 4;
const FANOUTS: Fanout[] = ["single", "spread", "first_n"];
const ARRANGE = ["auto", "on", "off"] as const;
type Arrange = (typeof ARRANGE)[number];

function bedTypesFor(printerProfile: SlicerProfile | undefined): string[] {
  const raw = printerProfile?.data?.curr_bed_type;
  if (Array.isArray(raw) && raw.length > 0) return raw.map(String);
  if (typeof raw === "string" && raw.trim()) return [raw];
  return FALLBACK_BED_TYPES;
}


interface ScopedOption {
  profile: SlicerProfile;
  /** Out-of-scope reason, null when the profile fits. */
  reason: string | null;
}

/** Compatible profiles first; out-of-scope ones only with "show all" -- or
 * when already selected, so a stale pick stays visible (with a warning). */
function scopedOptions(
  profiles: SlicerProfile[] | undefined,
  key: string | null,
  nozzle: number | null,
  showAll: boolean,
  selectedIds: (number | null)[],
): { options: ScopedOption[]; selectedOutOfScope: boolean } {
  const all = (profiles ?? []).map((profile) => ({ profile, reason: scopeMismatchReason(profile, key, nozzle) }));
  const options = [
    ...all.filter((o) => o.reason === null),
    ...all.filter((o) => o.reason !== null && (showAll || selectedIds.includes(o.profile.id))),
  ];
  return {
    options,
    selectedOutOfScope: all.some((o) => o.reason !== null && selectedIds.includes(o.profile.id)),
  };
}

function optionLabel(o: ScopedOption): string {
  return o.reason ? `${o.profile.name} (${o.reason})` : o.profile.name;
}

/** Memoized: hundreds of items x 6 selects must not re-render per keystroke. */
const ProfileItems = memo(function ProfileItems({ options }: { options: ScopedOption[] }) {
  return (
    <>
      {options.map((o) => (
        <SelectItem key={o.profile.id} value={String(o.profile.id)}>
          {optionLabel(o)}
        </SelectItem>
      ))}
    </>
  );
});

function fieldsFor(recipe: PrintRecipe | undefined) {
  const slots = recipe?.filament_profile_ids ?? [];
  const filaments = Array.from({ length: FILAMENT_SLOTS }, (_, i) => slots[i] ?? null);
  return {
    name: recipe?.name ?? "",
    printerProfileId: recipe?.printer_profile_id ?? null,
    processProfileId: recipe?.process_profile_id ?? null,
    filamentProfileIds: filaments,
    bedType: recipe?.bed_type ?? "",
    options: {
      bed_levelling: (recipe?.options?.bed_levelling as boolean | undefined) ?? true,
      flow_cali: (recipe?.options?.flow_cali as boolean | undefined) ?? true,
      timelapse: (recipe?.options?.timelapse as boolean | undefined) ?? false,
    } satisfies PlanOptions,
    arrange: (recipe?.options?.arrange == null ? "auto" : recipe.options.arrange ? "on" : "off") as Arrange,
    targetPrinterId: recipe?.target_printer_id ?? null,
    targetPrinterModel: recipe?.target_printer_model ?? "",
    fanout: recipe?.fanout ?? ("single" as Fanout),
    n: recipe?.n != null ? String(recipe.n) : "",
  };
}

export function RecipeForm({
  open,
  onOpenChange,
  recipe,
  onSaved,
  copy = false,
  onCopy,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  recipe?: PrintRecipe;
  onSaved?: (recipe: PrintRecipe) => void;
  /** `recipe` only seeds a new one. */
  copy?: boolean;
  /** Shows "Make a copy" on a recipe the user can't change. */
  onCopy?: () => void;
}) {
  const { t } = useTranslation();
  const isEdit = recipe !== undefined && !copy;
  const readOnly = isEdit && !canEditItem(recipe);
  const seed = () => {
    const f = fieldsFor(recipe);
    return copy ? { ...f, name: t("ownership.copyName", { name: f.name }) } : f;
  };
  const printerProfiles = useProfiles("printer");
  const processProfiles = useProfiles("process");
  const filamentProfiles = useProfiles("filament");
  const printers = usePrinters();
  const saveRecipe = useSaveRecipe();

  const [fields, setFields] = useState(seed);
  const [baseline, setBaseline] = useState(() => JSON.stringify(seed()));
  const [touchedN, setTouchedN] = useState(false);

  const [showAll, setShowAll] = useState(false);
  useOnOpen(open, () => {
    setFields(seed());
    setBaseline(JSON.stringify(seed()));
    setTouchedN(false);
    setShowAll(false);
  });
  useEffect(() => {
    if (open) {
      saveRecipe.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const dirty = JSON.stringify(fields) !== baseline;
  const base = useMemo(() => JSON.parse(baseline) as ReturnType<typeof fieldsFor>, [baseline]);

  const selectedPrinterProfile = (printerProfiles.data ?? []).find(
    (p) => p.id === fields.printerProfileId,
  );
  // Scope: the target printer when set (nozzle = live status -> last seen ->
  // 0.4), else the picked printer profile's own model/nozzle.
  const targetPrinter = (printers.data ?? []).find((p) => p.id === fields.targetPrinterId);
  const targetStatus = usePrinterStatus(targetPrinter?.id ?? 0, { enabled: targetPrinter != null });
  const targetNozzle = targetStatus.data?.nozzle_mm;
  const { printerProfileId, processProfileId, filamentProfileIds } = fields;
  const printerProfileData = printerProfiles.data;
  const processProfileData = processProfiles.data;
  const filamentProfileData = filamentProfiles.data;
  const { scopeNozzle, scopedPrinter, scopedProcess, scopedFilament } = useMemo(() => {
    const key = targetPrinter
      ? modelKey(targetPrinter.model)
      : (selectedPrinterProfile?.printer_model_key ?? modelKey(selectedPrinterProfile?.printer_model));
    const nozzle = targetPrinter
      ? (targetNozzle ?? targetPrinter.nozzle_mm ?? DEFAULT_NOZZLE)
      : (selectedPrinterProfile?.nozzle_mm ?? null);
    return {
      scopeNozzle: nozzle,
      scopedPrinter: scopedOptions(printerProfileData, targetPrinter ? key : null, nozzle, showAll, [printerProfileId]),
      scopedProcess: scopedOptions(processProfileData, key, nozzle, showAll, [processProfileId]),
      scopedFilament: scopedOptions(filamentProfileData, key, nozzle, showAll, filamentProfileIds),
    };
  }, [
    targetPrinter,
    targetNozzle,
    selectedPrinterProfile,
    printerProfileData,
    processProfileData,
    filamentProfileData,
    showAll,
    printerProfileId,
    processProfileId,
    filamentProfileIds,
  ]);
  const staleSelection = [scopedPrinter, scopedProcess, scopedFilament].some((o) => o.selectedOutOfScope);
  const bedTypes = bedTypesFor(selectedPrinterProfile);

  const nRequired = fields.fanout === "first_n";
  const nValue = fields.n.trim() === "" ? null : Number(fields.n);
  const nInvalid = nRequired && (nValue == null || !Number.isInteger(nValue) || nValue < 1);

  function setFilamentSlot(index: number, value: number | null) {
    setFields((f) => {
      const next = [...f.filamentProfileIds];
      next[index] = value;
      return { ...f, filamentProfileIds: next };
    });
  }

  /** Stored options this form doesn't edit survive a save; "auto" leaves `arrange` unset. */
  function recipeOptions(): Record<string, unknown> {
    const { arrange: _arrange, ...rest } = recipe?.options ?? {};
    return { ...rest, ...fields.options, ...(fields.arrange === "auto" ? {} : { arrange: fields.arrange === "on" }) };
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (fields.printerProfileId == null || fields.processProfileId == null) return;
    if (nInvalid) {
      setTouchedN(true);
      return;
    }
    const payload: PrintRecipeIn = {
      name: fields.name.trim(),
      printer_profile_id: fields.printerProfileId,
      process_profile_id: fields.processProfileId,
      filament_profile_ids: fields.filamentProfileIds,
      bed_type: fields.bedType || bedTypes[0] || FALLBACK_BED_TYPES[0],
      options: recipeOptions(),
      target_printer_id: fields.targetPrinterId,
      target_printer_model: fields.targetPrinterModel.trim() || null,
      fanout: fields.fanout,
      n: nRequired ? nValue : null,
    };
    saveRecipe.mutate(
      { id: copy ? undefined : recipe?.id, payload },
      { onSuccess: (r) => { onSaved?.(r); onOpenChange(false); } },
    );
  }

  const allProfiles = [...(printerProfiles.data ?? []), ...(processProfiles.data ?? []), ...(filamentProfiles.data ?? [])];
  const profileName = (id: number | null) =>
    id == null ? t("recipeForm.empty") : (allProfiles.find((p) => p.id === id)?.name ?? `#${id}`);
  const printerName = (id: number | null) =>
    id == null ? t("recipeForm.anyPrinter") : ((printers.data ?? []).find((p) => p.id === id)?.name ?? `#${id}`);
  const yesNo = (v: boolean) => (v ? t("editorPage.on") : t("editorPage.off"));
  type Fields = ReturnType<typeof fieldsFor>;
  /** Changed / was / reset props for a row (edit mode only: a new recipe has nothing to revert to). */
  function track<K extends keyof Fields>(key: K, fmt: (v: Fields[K]) => ReactNode, extra?: Partial<Fields>) {
    const changed = isEdit && JSON.stringify(fields[key]) !== JSON.stringify(base[key]);
    return {
      changed,
      was: fmt(base[key]),
      resetLabel: t("editorPage.reset"),
      onReset: () => setFields((f) => ({ ...f, [key]: base[key], ...extra })),
    };
  }
  const optionRow = (key: keyof PlanOptions, label: string) => {
    const changed = isEdit && fields.options[key] !== base.options[key];
    return (
      <SettingsRow
        key={key}
        label={label}
        changed={changed}
        was={yesNo(base.options[key])}
        resetLabel={t("editorPage.reset")}
        onReset={() => setFields((f) => ({ ...f, options: { ...f.options, [key]: base.options[key] } }))}
      >
        {(id) => (
          <Checkbox
            id={id}
            checked={fields.options[key]}
            onCheckedChange={(c) => setFields((f) => ({ ...f, options: { ...f.options, [key]: c === true } }))}
          />
        )}
      </SettingsRow>
    );
  };

  return (
    <EditorPage
      open={open}
      onOpenChange={onOpenChange}
      title={isEdit ? recipe.name : t("recipeForm.newTitle")}
      chip={t("recipeForm.chip")}
      meta={readOnly ? readOnlyText(t, recipe.created_by_username) : t("recipeForm.desc")}
      readOnly={readOnly}
      actions={
        readOnly && onCopy ? (
          <Button type="button" size="sm" onClick={onCopy}>
            {t("ownership.makeCopy")}
          </Button>
        ) : null
      }
      dirty={dirty}
      busy={saveRecipe.isPending}
      saveLabel={saveRecipe.isPending ? t("recipeForm.saving") : isEdit ? t("recipeForm.saveChanges") : t("recipeForm.create")}
      saveDisabled={fields.printerProfileId == null || fields.processProfileId == null}
      onSubmit={handleSubmit}
      error={saveRecipe.isError ? (saveRecipe.error instanceof ApiError ? saveRecipe.error.detail : t("recipeForm.couldNotSaveThisRecipe")) : null}
    >
      <EditorGrid>
        <SettingsCard title={t("recipeForm.cardRecipe")} className="h-full">
          <SettingsRow label={t("recipeForm.name")} width="full" {...track("name", (v) => v || "-")}>
            {(id) => <Input id={id} value={fields.name} onChange={(e) => setFields((f) => ({ ...f, name: e.target.value }))} required />}
          </SettingsRow>
          <SettingsRow label={t("recipeForm.targetPrinterOptional")} width="full" {...track("targetPrinterId", printerName)}>
            {(id) => (
              <Select
                aria-label={t("recipeForm.targetPrinter")}
                value={fields.targetPrinterId != null ? String(fields.targetPrinterId) : "any"}
                onValueChange={(v) => setFields((f) => ({ ...f, targetPrinterId: v === "any" ? null : Number(v) }))}
              >
                <SelectTrigger id={id} aria-label={t("recipeForm.targetPrinter")} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="any">{t("recipeForm.anyPrinter")}</SelectItem>
                  {(printers.data ?? []).map((p) => (
                    <SelectItem key={p.id} value={String(p.id)}>
                      {p.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          <SettingsRow label={t("recipeForm.targetModelOptional")} width="full" {...track("targetPrinterModel", (v) => v || "-")}>
            {(id) => (
              <Input
                id={id}
                placeholder={t("recipeForm.eGA1Mini")}
                value={fields.targetPrinterModel}
                onChange={(e) => setFields((f) => ({ ...f, targetPrinterModel: e.target.value }))}
              />
            )}
          </SettingsRow>
          <SettingsRow label={t("recipeForm.fanout")} width="full" {...track("fanout", (v) => t(`recipeForm.fanoutOpt.${v}`))}>
            {(id) => (
              <Select aria-label={t("recipeForm.fanout")} value={fields.fanout} onValueChange={(v) => setFields((f) => ({ ...f, fanout: v as Fanout }))}>
                <SelectTrigger id={id} aria-label={t("recipeForm.fanout")} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {FANOUTS.map((fo) => (
                    <SelectItem key={fo} value={fo}>
                      {t(`recipeForm.fanoutOpt.${fo}`)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          {nRequired ? (
            <SettingsRow label="N" {...track("n", (v) => v || "-")}>
              {(id) => (
                <Input
                  id={id}
                  type="number"
                  min={1}
                  value={fields.n}
                  onChange={(e) => setFields((f) => ({ ...f, n: e.target.value }))}
                  onBlur={() => setTouchedN(true)}
                  aria-invalid={touchedN && nInvalid}
                />
              )}
            </SettingsRow>
          ) : null}
          {nRequired && touchedN && nInvalid ? (
            <p role="alert" className="col-span-2 pb-2 text-xs text-destructive">
              {t("recipeForm.nInvalid")}
            </p>
          ) : null}
        </SettingsCard>

        <SettingsCard title={t("recipeForm.cardProfiles")} className="h-full">
          <SettingsRow
            label={t("recipeForm.printerProfile")}
            width="full"
            {...track("printerProfileId", profileName, { processProfileId: base.processProfileId, filamentProfileIds: base.filamentProfileIds })}
          >
            {(id) => (
              <Select
                aria-label={t("recipeForm.printerProfile")}
                value={fields.printerProfileId != null ? String(fields.printerProfileId) : ""}
                onValueChange={(v) =>
                  setFields((f) => ({ ...f, printerProfileId: Number(v), processProfileId: null, filamentProfileIds: Array(FILAMENT_SLOTS).fill(null) }))
                }
              >
                <SelectTrigger id={id} aria-label={t("recipeForm.printerProfile")} className="w-full">
                  <SelectValue placeholder={t("recipeForm.chooseAPrinterProfile")} />
                </SelectTrigger>
                <SelectContent>
                  <ProfileItems options={scopedPrinter.options} />
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          <SettingsRow label={t("recipeForm.processProfile")} width="full" {...track("processProfileId", profileName)}>
            {(id) => (
              <Select
                aria-label={t("recipeForm.processProfile")}
                value={fields.processProfileId != null ? String(fields.processProfileId) : ""}
                onValueChange={(v) => setFields((f) => ({ ...f, processProfileId: Number(v) }))}
                disabled={fields.printerProfileId == null}
              >
                <SelectTrigger id={id} aria-label={t("recipeForm.processProfile")} className="w-full">
                  <SelectValue placeholder={t("recipeForm.chooseAProcessProfile")} />
                </SelectTrigger>
                <SelectContent>
                  <ProfileItems options={scopedProcess.options} />
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          <SettingsRow label={t("recipeForm.bedType")} width="full" {...track("bedType", (v) => v || "-")}>
            {(id) => (
              <Select
                aria-label={t("recipeForm.bedType")}
                value={fields.bedType || bedTypes[0] || ""}
                onValueChange={(v) => setFields((f) => ({ ...f, bedType: v }))}
              >
                <SelectTrigger id={id} aria-label={t("recipeForm.bedType")} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {bedTypes.map((bt) => (
                    <SelectItem key={bt} value={bt}>
                      {bt}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
          <SettingsRow label={t("recipeForm.showAllProfiles")}>
            {(id) => <Checkbox id={id} checked={showAll} onCheckedChange={(c) => setShowAll(c === true)} />}
          </SettingsRow>
          <div className="col-span-2 flex flex-col gap-1 pb-2 pt-1">
            <p className="text-xs text-muted-foreground">
              {t("recipeForm.scopeNote", {
                who: targetPrinter ? t("recipeForm.scopeTarget") : t("recipeForm.scopeChosen"),
                nozzle: scopeNozzle != null ? ` (${scopeNozzle} mm)` : "",
              })}
            </p>
            {staleSelection ? (
              <p role="status" className="text-xs text-amber-600 dark:text-amber-400">
                {t("recipeForm.staleSelection")}
              </p>
            ) : null}
          </div>
        </SettingsCard>

        <SettingsCard title={t("recipeForm.filamentsAmsSlots")} className="h-full">
          {fields.filamentProfileIds.map((value, index) => {
            const changed = isEdit && value !== base.filamentProfileIds[index];
            return (
              <SettingsRow
                key={index}
                label={t("recipeForm.slot", { n: index + 1 })}
                width="full"
                changed={changed}
                was={profileName(base.filamentProfileIds[index])}
                resetLabel={t("editorPage.reset")}
                onReset={() => setFilamentSlot(index, base.filamentProfileIds[index])}
              >
                {(id) => (
                  <Select
                    aria-label={t("recipeForm.filamentSlot", { n: index + 1 })}
                    value={value != null ? String(value) : "none"}
                    onValueChange={(v) => setFilamentSlot(index, v === "none" ? null : Number(v))}
                    disabled={fields.printerProfileId == null}
                  >
                    <SelectTrigger id={id} aria-label={t("recipeForm.filamentSlot", { n: index + 1 })} className="w-full">
                      <SelectValue placeholder={t("recipeForm.slot", { n: index + 1 })} />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="none">{t("recipeForm.empty")}</SelectItem>
                      <ProfileItems options={scopedFilament.options} />
                    </SelectContent>
                  </Select>
                )}
              </SettingsRow>
            );
          })}
        </SettingsCard>

        <SettingsCard title={t("recipeForm.options")} className="h-full">
          {optionRow("bed_levelling", t("recipeForm.bedLevelling"))}
          {optionRow("flow_cali", t("recipeForm.flowCalibration"))}
          {optionRow("timelapse", t("recipeForm.timelapse"))}
          <SettingsRow label={t("recipeForm.arrange")} {...track("arrange", (v) => t(`recipeForm.arrangeOpt.${v}`))}>
            {(id) => (
              <Select aria-label={t("recipeForm.arrange")} value={fields.arrange} onValueChange={(v) => setFields((f) => ({ ...f, arrange: v as Arrange }))}>
                <SelectTrigger id={id} aria-label={t("recipeForm.arrange")} className="w-32">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {ARRANGE.map((a) => (
                    <SelectItem key={a} value={a}>
                      {t(`recipeForm.arrangeOpt.${a}`)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </SettingsRow>
        </SettingsCard>
      </EditorGrid>
    </EditorPage>
  );
}

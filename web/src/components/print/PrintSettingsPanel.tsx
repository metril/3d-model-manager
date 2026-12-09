/**
 * "Settings come from" panel shared by the Print dialog's Profile step and
 * the Slice dialog: a File settings / Recipe / As sliced switch, ONE fixed
 * context row whose contents swap by mode, a fixed-height banner, and a table
 * of the settings with a per-row Override / Reset. Controlled: the dialog owns
 * `base` and `overrides` and turns them into the request body
 * (`printSettings.ts`).
 *
 * Layout rules: nothing below the context row ever moves. The header and every
 * row share ONE grid template; rows, banner, context row, pills and buttons
 * have fixed sizes; selected/overridden state only changes colour; the save
 * form is a popover, never an inserted block.
 */
import { SaveIcon } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "@tanstack/react-router";

import { ApiError } from "@/api/client";
import { useRecipeSettings, useSaveRecipeFromSettings, type EmbeddedFilament, type EmbeddedSettings, type RecipeSettings } from "@/api/slicing";
import type { PrintRecipe, SettingOverrides } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import {
  BRIMS,
  PATTERNS,
  SUPPORT_TYPES,
  cleanOverrides,
  layerLabel,
  optionLabel,
  overrideCount,
  supportLabel,
  withCurrent,
  type Option,
  type SettingsBase,
} from "@/components/print/printSettings";
import type { FilamentOption } from "@/components/print/useFilamentOptions";

/** Shared by the header and every row. */
export const SETTINGS_GRID = "grid grid-cols-[160px_minmax(0,1fr)_84px_96px] items-center gap-4";

type Source = "file" | "recipe" | "override";
type Section = "machine" | "material" | "quality" | "infill" | "support";
const SECTIONS: Section[] = ["machine", "material", "quality", "infill", "support"];

interface Row {
  key: string;
  section: Section;
  label: string;
  value: string;
  swatch?: string | null;
  /** Recipe values still loading: the value cell shows a fixed-size skeleton. */
  loading?: boolean;
  was?: string;
  note?: string;
  alert?: string;
  source: Source;
  /** Present when the row can be overridden. */
  editor?: (value: ReactNode) => ReactNode;
  override?: () => void;
  reset?: () => void;
  locked?: boolean;
}

const BASES: SettingsBase[] = ["file", "recipe", "sliced"];

export interface RecipeOption {
  id: number;
  label: string;
  disabled?: boolean;
}

export interface PrintSettingsPanelProps {
  fileName: string;
  /** The file the settings come from (Save as recipe posts here); null when
   * there is no single file, which hides Save as recipe. */
  fileId: number | null;
  base: SettingsBase;
  /** Which segments exist for this file. */
  available: Record<SettingsBase, boolean>;
  onBase: (base: SettingsBase) => void;
  embedded?: EmbeddedSettings | null;
  recipe?: PrintRecipe | null;
  overrides: SettingOverrides;
  onOverrides: (next: SettingOverrides) => void;
  printerId?: number | null;
  printerName?: string | null;
  /** Blocking reason the file does not fit the target printer. */
  printerBlock?: string | null;
  filamentOptions?: FilamentOption[];
  recipes?: RecipeOption[];
  recipeId?: number | null;
  onRecipe?: (id: number) => void;
}

const SAVE_ERRORS: Record<string, string> = {
  recipe_name_taken: "printSettings.saveErr.nameTaken",
  profile_name_taken: "printSettings.saveErr.profileTaken",
  file_settings_unavailable: "printSettings.saveErr.unavailable",
  file_settings_printer_profile_unresolved: "printSettings.saveErr.printerUnresolved",
};

/** "cover_L.gcode.3mf" -> "cover_L". */
function fileStem(name: string): string {
  return name.replace(/\.gcode\.3mf$/i, "").replace(/\.[^./]+$/, "");
}

/** "Bambu Lab A1 mini 0.4 nozzle" -> "A1 mini". */
function printerShort(id: string | null | undefined): string {
  return (id ?? "").replace(/^Bambu Lab\s+/i, "").replace(/\s+[\d.]+\s*nozzle$/i, "").trim();
}

export function PrintSettingsPanel(props: PrintSettingsPanelProps) {
  const { t } = useTranslation();
  const { base, available, overrides, recipe, embedded } = props;
  // Save as recipe: the popover, the saved hint, and the recipe to preselect
  // the next time Recipe is chosen.
  const [saveOpen, setSaveOpen] = useState(false);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [savedName, setSavedName] = useState<string | null>(null);
  const [pendingRecipe, setPendingRecipe] = useState<number | null>(null);
  const save = useSaveRecipeFromSettings(props.fileId);

  // A different file or printer is a different save context: drop the hint,
  // the preselected recipe, the draft name and the open popover.
  const contextKey = `${props.fileId ?? ""}:${props.printerId ?? ""}`;
  const [seenKey, setSeenKey] = useState(contextKey);
  if (seenKey !== contextKey) {
    setSeenKey(contextKey);
    setSavedName(null);
    setPendingRecipe(null);
    setName("");
    setSaveOpen(false);
    setError(null);
  }
  const recipeQ = useRecipeSettings(base === "recipe" ? props.recipeId : null);

  // Any edit to the overrides makes the "saved" hint stale.
  const rows = buildRows(
    {
      ...props,
      onOverrides: (next) => {
        setSavedName(null);
        props.onOverrides(next);
      },
    },
    t,
    base === "recipe" && props.recipeId != null ? { data: recipeQ.data ?? null, loading: recipeQ.data == null && !recipeQ.isError } : null,
  );
  const nOv = base === "sliced" ? 0 : overrideCount(overrides);
  const nDiff = base === "recipe" ? rows.filter((r) => r.was && r.source !== "override").length : 0;

  function defaultName(): string {
    const layer = overrides.layer_height ?? embedded?.settings?.layer_height ?? embedded?.layer_height;
    const printer = printerShort(embedded?.printer_settings_id) || props.printerName || "";
    const tail = [printer, layer != null ? `${layer.toFixed(2)}mm` : ""].filter(Boolean).join(" ");
    return [fileStem(props.fileName), tail].filter(Boolean).join(" · ");
  }
  function openSave(open: boolean) {
    setSaveOpen(open);
    if (open) {
      setName(defaultName());
      setError(null);
    }
  }
  function submitSave(e: FormEvent) {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    const ov = cleanOverrides(overrides);
    save.mutate(
      { name: trimmed, ...(ov ? { overrides: ov } : {}), ...(props.printerId != null ? { printer_id: props.printerId } : {}) },
      {
        onSuccess: (created) => {
          setSaveOpen(false);
          setSavedName(created.name);
          setPendingRecipe(created.id);
        },
        onError: (err) => {
          const code = err instanceof ApiError ? (err.code ?? err.detail) : "";
          const known = Object.keys(SAVE_ERRORS).find((k) => code === k || code.startsWith(`${k}:`));
          const key = known ? SAVE_ERRORS[known] : null;
          if (known === "profile_name_taken" && err instanceof ApiError) setError(t(key!, { detail: err.detail.replace(/^profile_name_taken:\s*/, "") }));
          else setError(key ? t(key) : err instanceof ApiError ? err.detail : t("printSettings.saveErr.generic"));
        },
      },
    );
  }
  function pickBase(b: SettingsBase) {
    setSaveOpen(false);
    if (b === "recipe" && pendingRecipe != null) {
      props.onRecipe?.(pendingRecipe);
      setPendingRecipe(null);
    }
    props.onBase(b);
  }

  const headline =
    base === "sliced"
      ? t("printSettings.headlineSliced")
      : base === "recipe"
        ? t("printSettings.headlineRecipe", { name: recipe?.name ?? t("printSettings.noRecipe") })
        : t("printSettings.headlineFile", { name: props.fileName, overrides: t("printSettings.overrideCount", { count: nOv }) });
  const subline =
    base === "sliced"
      ? t("printSettings.subSliced")
      : base === "recipe"
        ? t("printSettings.subRecipe", { count: nDiff })
        : t("printSettings.subFile");
  const bannerTone = base === "recipe" ? "border-sky-500/40 bg-sky-500/10" : "border-primary/40 bg-primary/10";
  const segments = BASES.filter((b) => available[b]);
  const recipes = props.recipes ?? [];

  return (
    <div className="space-y-4" data-testid="print-settings-panel">
      <div className="space-y-2">
        <div className="text-sm font-medium text-muted-foreground">{t("printSettings.comesFrom")}</div>
        <div
          role="radiogroup"
          aria-label={t("printSettings.comesFrom")}
          className="grid gap-1 rounded-lg border border-border bg-muted/40 p-1"
          style={{ gridTemplateColumns: `repeat(${segments.length}, minmax(0, 1fr))` }}
        >
          {segments.map((b) => (
            <button
              key={b}
              type="button"
              role="radio"
              aria-checked={base === b}
              onClick={() => pickBase(b)}
              className={cn(
                "box-border flex h-10 items-center justify-center rounded-md border border-transparent px-3 text-sm font-semibold whitespace-nowrap transition-colors",
                base === b
                  ? "bg-primary/15 text-foreground ring-1 ring-inset ring-primary/50"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {t(`printSettings.base.${b}`)}
            </button>
          ))}
        </div>

        <div className="relative box-border flex h-12 items-center gap-3" data-testid="settings-context">
          {base === "recipe" ? (
            recipes.length === 0 ? (
              <p className="min-w-0 flex-1 truncate text-sm text-muted-foreground">
                {t("printSettings.noRecipes")}{" "}
                <Link to="/inventory/profiles" search={{ tab: "recipes" }} className="underline">
                  {t("printSettings.createRecipe")}
                </Link>
              </p>
            ) : (
              <>
                <label htmlFor="print-settings-recipe" className="sr-only">
                  {t("printSettings.base.recipe")}
                </label>
                <select
                  id="print-settings-recipe"
                  value={props.recipeId != null ? String(props.recipeId) : ""}
                  onChange={(e) => props.onRecipe?.(Number(e.target.value))}
                  className="box-border h-10 min-w-0 flex-1 rounded-lg border border-input bg-background px-3 text-sm text-foreground outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
                >
                  {props.recipeId == null ? (
                    <option value="" disabled>
                      {t("printSettings.chooseRecipe")}
                    </option>
                  ) : null}
                  {recipes.map((r) => (
                    <option key={r.id} value={String(r.id)} disabled={r.disabled}>
                      {r.label}
                    </option>
                  ))}
                </select>
                {props.recipeId != null ? (
                  <Link
                    to="/inventory/profiles"
                    search={{ tab: "recipes", edit: props.recipeId, all: 1 }}
                    target="_blank"
                    className="box-border inline-flex h-9 w-35 flex-none items-center justify-center rounded-lg border border-border text-sm font-semibold text-foreground no-underline transition-colors hover:bg-muted"
                  >
                    {t("printSettings.editRecipe")}
                  </Link>
                ) : (
                  <span
                    aria-disabled="true"
                    className="box-border inline-flex h-9 w-35 flex-none items-center justify-center rounded-lg border border-border text-sm font-semibold text-muted-foreground opacity-50"
                  >
                    {t("printSettings.editRecipe")}
                  </span>
                )}
              </>
            )
          ) : (
            <>
              <span className="min-w-0 flex-1 truncate text-sm text-muted-foreground">
                {base === "file" && savedName != null
                  ? t("printSettings.saved", { name: savedName })
                  : t(`printSettings.hint.${base}`)}
              </span>
              {base === "file" && embedded != null && props.fileId != null ? (
                <Popover open={saveOpen} onOpenChange={openSave}>
                  <PopoverTrigger asChild>
                    <Button
                      type="button"
                      variant="outline"
                      className="box-border h-9 w-35 flex-none gap-1.5 border-primary px-0 text-sm font-semibold text-primary hover:bg-primary/10 hover:text-primary"
                    >
                      <SaveIcon className="size-3.5" aria-hidden="true" />
                      {t("printSettings.saveAsRecipe")}
                    </Button>
                  </PopoverTrigger>
                  <PopoverContent align="end" sideOffset={6} className="w-[380px] gap-3 p-4" data-testid="save-recipe-popover">
                    <form onSubmit={submitSave} className="flex flex-col gap-3">
                      <div className="text-base font-semibold text-foreground">{t("printSettings.saveTitle")}</div>
                      <label htmlFor="print-settings-recipe-name" className="flex flex-col gap-1.5 text-sm text-muted-foreground">
                        {t("printSettings.saveName")}
                        <Input
                          id="print-settings-recipe-name"
                          className="h-10"
                          value={name}
                          onChange={(e) => {
                            setName(e.target.value);
                            setError(null);
                          }}
                        />
                      </label>
                      <div className="text-sm leading-normal text-muted-foreground">
                        {nOv > 0
                          ? t("printSettings.saveSummaryOverrides", { overrides: t("printSettings.overrideCount", { count: nOv }) })
                          : t("printSettings.saveSummary")}
                      </div>
                      {error ? (
                        <p role="alert" className="text-sm text-destructive">
                          {error}
                        </p>
                      ) : null}
                      <div className="flex justify-end gap-2">
                        <Button type="button" variant="outline" className="h-9 w-24" onClick={() => openSave(false)}>
                          {t("printSettings.cancel")}
                        </Button>
                        <Button type="submit" className="h-9 w-24" disabled={save.isPending || !name.trim()}>
                          {t("printSettings.save")}
                        </Button>
                      </div>
                    </form>
                  </PopoverContent>
                </Popover>
              ) : null}
            </>
          )}
        </div>
      </div>

      <div
        className={cn("box-border flex h-[68px] flex-col justify-center overflow-hidden rounded-lg border px-4", bannerTone)}
        data-testid="print-settings-banner"
      >
        <div className="truncate text-base font-semibold">{headline}</div>
        <div className="mt-1 truncate text-sm opacity-90">{subline}</div>
      </div>

      {rows.length > 0 ? (
        <div className="overflow-hidden rounded-lg border border-border bg-card" role="table" aria-label={t("printSettings.table")} data-testid="settings-table">
          <div
            role="row"
            className={cn(SETTINGS_GRID, "box-border h-9 bg-muted/50 px-4 text-xs font-semibold tracking-wide text-muted-foreground uppercase")}
            data-testid="settings-head"
          >
            <span role="columnheader">{t("printSettings.colSetting")}</span>
            <span role="columnheader">{t("printSettings.colValue")}</span>
            <span role="columnheader" className="text-center">{t("printSettings.colSource")}</span>
            <span role="columnheader" className="text-center">{t("printSettings.colAction")}</span>
          </div>
          {SECTIONS.map((sec) => {
            const group = rows.filter((r) => r.section === sec);
            if (group.length === 0) return null;
            return (
              <div key={sec} role="rowgroup">
                <div className="box-border flex h-[34px] items-end px-4 pb-1.5 text-xs font-semibold tracking-wider text-primary uppercase">
                  {t(`printSettings.section.${sec}`)}
                </div>
                {group.map((r, i) => (
                  <SettingRow key={r.key} row={r} index={i} locked={base === "sliced" || r.locked === true} />
                ))}
              </div>
            );
          })}
          <div className="h-2" />
        </div>
      ) : null}
    </div>
  );
}

const PILL: Record<Source, string> = {
  file: "border-border bg-muted text-foreground/80",
  recipe: "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-300",
  override: "border-warning/50 bg-warning/10 text-warning",
};

function SettingRow({ row, index, locked }: { row: Row; index: number; locked: boolean }) {
  const { t } = useTranslation();
  const overridden = row.source === "override";
  const editing = overridden && row.editor && !locked;
  const sub = [row.was ? (
    <span key="was">
      {t("printSettings.file")} <s>{row.was}</s>
    </span>
  ) : null, row.was && row.note ? " · " : null, row.note ?? null];
  return (
    <div
      role="row"
      data-testid={`setting-row-${row.key}`}
      className={cn(
        SETTINGS_GRID,
        "mx-2 box-border h-14 rounded-lg px-2",
        overridden || row.was ? "bg-warning/10" : index % 2 === 0 ? "bg-muted/50" : "bg-muted/25",
      )}
    >
      <span role="cell" className="truncate text-sm font-medium text-muted-foreground">{row.label}</span>
      <div role="cell" className="flex min-w-0 flex-col justify-center gap-0.5">
        {editing ? (
          row.editor!(null)
        ) : (
          <div className="flex min-w-0 items-center gap-2">
            {row.swatch !== undefined ? (
              <span
                aria-hidden="true"
                className="size-3.5 shrink-0 rounded border border-border"
                style={{ backgroundColor: row.swatch ?? "transparent" }}
              />
            ) : null}
            {row.loading ? (
              <span aria-hidden="true" data-testid={`skeleton-${row.key}`} className="block h-5 w-32 max-w-full animate-pulse rounded bg-muted-foreground/20" />
            ) : (
              <span className="block h-5 min-w-0 truncate text-sm leading-5 font-semibold text-foreground" title={row.value}>
                {row.value}
              </span>
            )}
          </div>
        )}
        {row.alert ? (
          <span role="alert" className="block h-4 truncate text-xs leading-4 font-medium text-destructive" title={row.alert}>
            {row.alert}
          </span>
        ) : row.was || row.note ? (
          <span className="block h-4 truncate text-xs leading-4 text-muted-foreground">{sub}</span>
        ) : null}
      </div>
      <span
        role="cell"
        data-testid={`source-${row.key}`}
        className={cn("box-border w-[84px] justify-self-center rounded-full border py-[3px] text-center text-xs font-semibold", PILL[row.source])}
      >
        {t(`printSettings.source.${row.source}`)}
      </span>
      <div role="cell" className="flex justify-center">
        {locked || (!row.override && !row.reset) ? (
          <span className="box-border flex h-[34px] w-24 items-center justify-center text-xs text-muted-foreground">
            {t("printSettings.locked")}
          </span>
        ) : overridden ? (
          <button
            type="button"
            onClick={row.reset}
            aria-label={t("printSettings.resetRow", { name: row.label })}
            className="box-border h-[34px] w-24 rounded-lg border border-warning/50 bg-warning/10 text-sm text-warning transition-colors hover:bg-warning/20"
          >
            {t("printSettings.reset")}
          </button>
        ) : (
          <button
            type="button"
            onClick={row.override}
            aria-label={t("printSettings.overrideRow", { name: row.label })}
            className="box-border h-[34px] w-24 rounded-lg border border-input bg-transparent text-sm transition-colors hover:bg-muted"
          >
            {t("printSettings.override")}
          </button>
        )}
      </div>
    </div>
  );
}

// -- editors -----------------------------------------------------------------

function NumberEditor({
  label,
  value,
  min,
  max,
  step,
  suffix,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  suffix?: string;
  onChange: (n: number) => void;
}) {
  const [draft, setDraft] = useState(String(value));
  return (
    <div className="flex items-center gap-2">
      <Input
        type="number"
        aria-label={label}
        className="h-8 w-24"
        min={min}
        max={max}
        step={step}
        value={draft}
        onChange={(e) => {
          setDraft(e.target.value);
          const n = Number(e.target.value);
          if (e.target.value !== "" && Number.isFinite(n) && n >= min && n <= max) onChange(n);
        }}
      />
      {suffix ? <span className="text-sm text-muted-foreground">{suffix}</span> : null}
    </div>
  );
}

function OptionEditor({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string;
  options: Option[];
  onChange: (v: string) => void;
}) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger aria-label={label} className="h-8 w-48 max-w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {withCurrent(options, value).map((o) => (
          <SelectItem key={o.value} value={o.value}>{o.label}</SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

// -- row model ----------------------------------------------------------------

type T = (key: string, vars?: Record<string, unknown>) => string;

interface RecipeState {
  data: RecipeSettings | null;
  loading: boolean;
}

function buildRows(p: PrintSettingsPanelProps, t: T, rec: RecipeState | null): Row[] {
  const { base, embedded, recipe, overrides: ov, onOverrides } = p;
  const s = embedded?.settings ?? null;
  const rows: Row[] = [];
  const editable = base !== "sliced";
  const recipeMode = base === "recipe";
  const rs = recipeMode ? (rec?.data?.settings ?? null) : null;
  const rLoading = recipeMode && (rec?.loading ?? false);
  const set = (patch: Partial<SettingOverrides>) => onOverrides({ ...ov, ...patch });
  const drop = (...keys: (keyof SettingOverrides)[]) => {
    const next = { ...ov };
    for (const k of keys) delete next[k];
    onOverrides(next);
  };
  const baseSource: Source = recipeMode ? "recipe" : "file";

  /** Value/was for one setting. In Recipe mode the value is the recipe's
   * (a skeleton while it loads, a dash when the recipe doesn't set it) and
   * `was` the file's when they differ. */
  const shownFor = (overridden: boolean, ovText: string, fileText: string | null, recipeText: string | null) => {
    const loading = !overridden && rLoading;
    const value = overridden ? ovText : recipeMode ? (recipeText ?? "—") : (fileText ?? "");
    const was =
      overridden ? (fileText ?? undefined) : recipeMode && recipeText != null && fileText != null && recipeText !== fileText ? fileText : undefined;
    return { value, was, loading };
  };

  // Machine: printer + process preset, never overridable.
  const filePrinter = embedded?.printer_settings_id ?? null;
  const recipePrinter = recipe?.printer_profile_name ?? rec?.data?.printer_settings_id ?? null;
  const recipeProcess = recipe?.process_profile_name ?? rec?.data?.print_settings_id ?? null;
  if (filePrinter || recipeMode) {
    rows.push({
      key: "printer",
      section: "machine",
      label: t("printSettings.printer"),
      value: recipeMode ? (recipePrinter ?? "—") : (filePrinter ?? ""),
      source: baseSource,
      locked: true,
      note: p.printerBlock || base === "sliced" || !p.printerName ? undefined : t("printSettings.matchesPrinter"),
      alert: p.printerBlock ?? undefined,
    });
  }
  const fileProcess = embedded?.print_settings_id ?? null;
  if (fileProcess || recipeMode) {
    const { value, was } = shownFor(false, "", fileProcess, recipeProcess);
    rows.push({ key: "process", section: "machine", label: t("printSettings.process"), value, was, source: baseSource, locked: true });
  }

  // Material: one row per filament slot.
  const fileSlots: EmbeddedFilament[] = embedded?.filaments ?? [];
  const recipeSlots = recipeMode ? (rec?.data?.filaments ?? []) : [];
  // In Recipe mode the slot count comes from the recipe itself (known before
  // its settings resolve), so the row set never changes on load.
  const recipeCount = recipe?.filament_profile_ids?.length;
  const slotCount = recipeMode && recipeCount != null ? recipeCount : Math.max(fileSlots.length, recipeSlots.length);
  const slots: EmbeddedFilament[] = Array.from(
    { length: Math.max(slotCount, recipeMode ? 0 : fileSlots.length) },
    (_v, k): EmbeddedFilament => fileSlots[k] ?? { slot: k, settings_id: null, type: null, colour: null },
  );
  slots.forEach((f, i) => {
    const key = `filament-${f.slot}`;
    const chosenId = ov.filament_profile_ids?.[String(f.slot)];
    const chosen = chosenId != null ? p.filamentOptions?.find((o) => o.profileId === chosenId) : undefined;
    const rf = recipeMode ? (recipeSlots[i] ?? null) : null;
    const recipeName = rf?.settings_id ?? null;
    if (!f.settings_id && !recipeName && chosenId == null && !recipeMode) return;
    const overridden = chosenId != null;
    const label = slots.length > 1 ? t("printSettings.filamentN", { n: i + 1 }) : t("printSettings.filament");
    const profileDiffers = overridden && chosen != null && chosen.label !== f.settings_id;
    const shown = shownFor(overridden, chosen?.label ?? `#${chosenId}`, f.settings_id ?? null, recipeName);
    const row: Row = {
      key,
      section: "material",
      label,
      value: shown.value,
      loading: shown.loading,
      swatch: overridden ? (chosen?.colour ?? null) : recipeMode ? (rf?.colour ?? null) : (f.colour ?? null),
      was: shown.was,
      note: overridden ? ([chosen?.note, profileDiffers ? t("printSettings.reslices") : null].filter(Boolean).join(" · ") || undefined) : undefined,
      source: overridden ? "override" : baseSource,
    };
    if (editable) {
      const options = p.filamentOptions ?? [];
      row.override = () => {
        const first = options[0];
        if (first) set({ filament_profile_ids: { ...ov.filament_profile_ids, [String(f.slot)]: first.profileId } });
      };
      row.reset = () => {
        const next = { ...ov.filament_profile_ids };
        delete next[String(f.slot)];
        if (Object.keys(next).length === 0) drop("filament_profile_ids");
        else onOverrides({ ...ov, filament_profile_ids: next });
      };
      row.editor = () => (
        <Select
          value={String(chosenId ?? "")}
          onValueChange={(v) => set({ filament_profile_ids: { ...ov.filament_profile_ids, [String(f.slot)]: Number(v) } })}
        >
          <SelectTrigger aria-label={label} className="h-8 w-56 max-w-full">
            <SelectValue placeholder={t("printSettings.pickFilament")} />
          </SelectTrigger>
          <SelectContent>
            {options.map((o) => (
              <SelectItem key={o.profileId} value={String(o.profileId)}>
                {o.label}
                {o.note ? ` · ${o.note}` : ""}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      );
      if (options.length === 0 && !overridden) row.override = undefined;
    }
    rows.push(row);
  });

  // A numeric setting.
  const numberRow = (
    key: "layer_height" | "wall_loops",
    section: Section,
    label: string,
    fileVal: number | null | undefined,
    recipeVal: number | null | undefined,
    fmt: (n: number) => string,
    cfg: { min: number; max: number; step: number; suffix?: string },
  ) => {
    const overridden = ov[key] !== undefined;
    if (fileVal == null && recipeVal == null && !overridden && !recipeMode) return;
    const cur = overridden ? (ov[key] as number) : ((recipeMode ? (recipeVal ?? fileVal) : fileVal) ?? 0);
    const shown = shownFor(overridden, fmt(cur), fileVal != null ? fmt(fileVal) : null, recipeVal != null ? fmt(recipeVal) : null);
    const row: Row = { key, section, label, value: shown.value, loading: shown.loading, was: shown.was, source: overridden ? "override" : baseSource };
    if (editable) {
      row.override = () => set({ [key]: cur });
      row.reset = () => drop(key);
      row.editor = () => <NumberEditor label={label} value={cur} onChange={(n) => set({ [key]: n })} {...cfg} />;
    }
    rows.push(row);
  };
  numberRow("layer_height", "quality", t("printSettings.layer"), s?.layer_height ?? embedded?.layer_height, rs?.layer_height, layerLabel, { min: 0.04, max: 1, step: 0.01, suffix: "mm" });
  numberRow("wall_loops", "quality", t("printSettings.walls"), s?.wall_loops, rs?.wall_loops, String, { min: 1, max: 20, step: 1 });

  // Shells: one row, two layer counts.
  {
    const base_ = recipeMode ? rs : s;
    const top = ov.top_shell_layers ?? base_?.top_shell_layers ?? s?.top_shell_layers;
    const bottom = ov.bottom_shell_layers ?? base_?.bottom_shell_layers ?? s?.bottom_shell_layers;
    const shellOv = ov.top_shell_layers !== undefined || ov.bottom_shell_layers !== undefined;
    if ((top != null && bottom != null) || recipeMode) {
      const fmt = (a: number, b: number) => t("printSettings.shellsValue", { top: a, bottom: b });
      const fileText = s?.top_shell_layers != null && s.bottom_shell_layers != null ? fmt(s.top_shell_layers, s.bottom_shell_layers) : null;
      const recipeText = rs?.top_shell_layers != null && rs.bottom_shell_layers != null ? fmt(rs.top_shell_layers, rs.bottom_shell_layers) : null;
      const shown = shownFor(shellOv, top != null && bottom != null ? fmt(top, bottom) : "", fileText, recipeText);
      rows.push({
        key: "shells",
        section: "quality",
        label: t("printSettings.shells"),
        value: shown.value,
        loading: shown.loading,
        was: shown.was,
        source: shellOv ? "override" : baseSource,
        ...(editable && top != null && bottom != null
          ? {
              override: () => set({ top_shell_layers: top, bottom_shell_layers: bottom }),
              reset: () => drop("top_shell_layers", "bottom_shell_layers"),
              editor: () => (
                <div className="flex items-center gap-2">
                  <NumberEditor label={t("printSettings.top")} value={top} min={0} max={50} step={1} onChange={(n) => set({ top_shell_layers: n })} />
                  <span className="text-muted-foreground">/</span>
                  <NumberEditor label={t("printSettings.bottom")} value={bottom} min={0} max={50} step={1} onChange={(n) => set({ bottom_shell_layers: n })} />
                </div>
              ),
            }
          : {}),
      });
    }
  }

  // Infill density ("15%").
  {
    const fileVal = s?.sparse_infill_density ?? null;
    const recipeVal = rs?.sparse_infill_density ?? null;
    const overridden = ov.sparse_infill_density !== undefined;
    if (fileVal || recipeVal || overridden || recipeMode) {
      const cur = overridden ? (ov.sparse_infill_density as string) : ((recipeMode ? (recipeVal ?? fileVal) : fileVal) ?? "0%");
      const shown = shownFor(overridden, cur, fileVal, recipeVal);
      rows.push({
        key: "infill",
        section: "infill",
        label: t("printSettings.infill"),
        value: shown.value,
        loading: shown.loading,
        was: shown.was,
        source: overridden ? "override" : baseSource,
        ...(editable
          ? {
              override: () => set({ sparse_infill_density: cur }),
              reset: () => drop("sparse_infill_density"),
              editor: () => (
                <NumberEditor
                  label={t("printSettings.infill")}
                  value={Number.parseFloat(cur) || 0}
                  min={0}
                  max={100}
                  step={5}
                  suffix="%"
                  onChange={(n) => set({ sparse_infill_density: `${n}%` })}
                />
              ),
            }
          : {}),
      });
    }
  }

  const choiceRow = (
    key: "sparse_infill_pattern" | "brim_type",
    rowKey: string,
    section: Section,
    label: string,
    options: Option[],
    fileVal: string | null | undefined,
    recipeVal: string | null | undefined,
  ) => {
    const overridden = ov[key] !== undefined;
    if (!fileVal && !recipeVal && !overridden && !recipeMode) return;
    const cur = overridden ? (ov[key] as string) : (((recipeMode ? (recipeVal ?? fileVal) : fileVal) ?? options[0]?.value) as string);
    const shown = shownFor(overridden, optionLabel(options, cur), fileVal ? optionLabel(options, fileVal) : null, recipeVal ? optionLabel(options, recipeVal) : null);
    rows.push({
      key: rowKey,
      section,
      label,
      value: shown.value,
      loading: shown.loading,
      was: shown.was,
      source: overridden ? "override" : baseSource,
      ...(editable
        ? {
            override: () => set({ [key]: cur }),
            reset: () => drop(key),
            editor: () => <OptionEditor label={label} value={cur} options={options} onChange={(v) => set({ [key]: v })} />,
          }
        : {}),
    });
  };
  choiceRow("sparse_infill_pattern", "pattern", "infill", t("printSettings.pattern"), PATTERNS, s?.sparse_infill_pattern, rs?.sparse_infill_pattern);

  // Supports: on/off + type.
  {
    const baseS = recipeMode ? rs : s;
    const enabled = ov.enable_support ?? baseS?.enable_support ?? s?.enable_support;
    const type = ov.support_type ?? baseS?.support_type ?? s?.support_type;
    const supOv = ov.enable_support !== undefined || ov.support_type !== undefined;
    if (enabled != null || recipeMode) {
      const fileText = s?.enable_support != null ? supportLabel(s.enable_support, s.support_type) : null;
      const recipeText = rs?.enable_support != null ? supportLabel(rs.enable_support, rs.support_type) : null;
      const shown = shownFor(supOv, enabled != null ? supportLabel(enabled, type) : "", fileText, recipeText);
      rows.push({
        key: "supports",
        section: "support",
        label: t("printSettings.supports"),
        value: shown.value,
        loading: shown.loading,
        was: shown.was,
        source: supOv ? "override" : baseSource,
        ...(editable && enabled != null
          ? {
              override: () => set({ enable_support: enabled, ...(type ? { support_type: type } : {}) }),
              reset: () => drop("enable_support", "support_type"),
              editor: () => (
                <div className="flex items-center gap-3">
                  <Switch
                    aria-label={t("printSettings.supports")}
                    checked={enabled}
                    onCheckedChange={(on) => set({ enable_support: on })}
                  />
                  {enabled ? (
                    <OptionEditor
                      label={t("printSettings.supportType")}
                      value={type ?? SUPPORT_TYPES[0].value}
                      options={SUPPORT_TYPES}
                      onChange={(v) => set({ support_type: v })}
                    />
                  ) : null}
                </div>
              ),
            }
          : {}),
      });
    }
  }
  choiceRow("brim_type", "brim", "support", t("printSettings.brim"), BRIMS, s?.brim_type, rs?.brim_type);
  return rows;
}

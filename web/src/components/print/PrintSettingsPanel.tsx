/**
 * "Settings come from" panel shared by the Print dialog's Profile step and
 * the Slice dialog: a File settings / Recipe / As sliced switch, a one-line
 * banner naming what will be used, and a table of the settings with a
 * per-row Override / Reset. Controlled: the dialog owns `base` and
 * `overrides` and turns them into the request body (`printSettings.ts`).
 *
 * Layout rules: the header and every row share ONE grid template, source
 * pills and action buttons have fixed widths, and a selected/overridden state
 * only changes colour, never size.
 */
import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import type { EmbeddedFilament, EmbeddedSettings } from "@/api/slicing";
import type { PrintRecipe, SettingOverrides } from "@/api/types";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import {
  BRIMS,
  PATTERNS,
  SUPPORT_TYPES,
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

interface Row {
  key: string;
  label: string;
  value: string;
  swatch?: string | null;
  was?: string;
  note?: ReactNode;
  alert?: string;
  source: Source;
  /** Present when the row can be overridden. */
  editor?: (value: ReactNode) => ReactNode;
  override?: () => void;
  reset?: () => void;
  locked?: boolean;
}

const BASES: SettingsBase[] = ["file", "recipe", "sliced"];

export interface PrintSettingsPanelProps {
  fileName: string;
  base: SettingsBase;
  /** Which segments exist for this file. */
  available: Record<SettingsBase, boolean>;
  onBase: (base: SettingsBase) => void;
  embedded?: EmbeddedSettings | null;
  recipe?: PrintRecipe | null;
  /** Names of the recipe's filament profiles, per slot. */
  recipeFilaments?: (string | null)[];
  overrides: SettingOverrides;
  onOverrides: (next: SettingOverrides) => void;
  printerName?: string | null;
  /** Blocking reason the file does not fit the target printer. */
  printerBlock?: string | null;
  filamentOptions?: FilamentOption[];
  /** The recipe list, shown while Recipe is selected. */
  recipePicker?: ReactNode;
}

export function PrintSettingsPanel(props: PrintSettingsPanelProps) {
  const { t } = useTranslation();
  const { base, available, onBase, overrides, recipe } = props;
  const rows = buildRows(props, t);
  const nOv = base === "sliced" ? 0 : overrideCount(overrides);
  const nDiff = base === "recipe" ? rows.filter((r) => r.was && r.source !== "override").length : 0;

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
  const bannerTone =
    base === "recipe" ? "border-sky-500/40 bg-sky-500/10" : "border-primary/40 bg-primary/10";
  const segments = BASES.filter((b) => available[b]);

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
              onClick={() => onBase(b)}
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
        <p className="min-h-[18px] text-sm text-muted-foreground">{t(`printSettings.hint.${base}`)}</p>
      </div>

      <div className={cn("min-h-[68px] rounded-lg border px-4 py-3", bannerTone)} data-testid="print-settings-banner">
        <div className="text-base font-semibold">{headline}</div>
        <div className="mt-1 text-sm opacity-90">{subline}</div>
      </div>

      {base === "recipe" && props.recipePicker ? <div className="space-y-2">{props.recipePicker}</div> : null}

      {rows.length > 0 ? (
        <div className="overflow-hidden rounded-lg border border-border" role="table" aria-label={t("printSettings.table")}>
          <div
            role="row"
            className={cn(SETTINGS_GRID, "h-9 bg-muted/50 px-4 text-xs font-semibold tracking-wide text-muted-foreground uppercase")}
            data-testid="settings-head"
          >
            <span role="columnheader">{t("printSettings.colSetting")}</span>
            <span role="columnheader">{t("printSettings.colValue")}</span>
            <span role="columnheader" className="text-center">{t("printSettings.colSource")}</span>
            <span role="columnheader" className="text-center">{t("printSettings.colAction")}</span>
          </div>
          {rows.map((r) => (
            <SettingRow key={r.key} row={r} locked={base === "sliced" || r.locked === true} />
          ))}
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

function SettingRow({ row, locked }: { row: Row; locked: boolean }) {
  const { t } = useTranslation();
  const overridden = row.source === "override";
  const editing = overridden && row.editor && !locked;
  return (
    <div
      role="row"
      data-testid={`setting-row-${row.key}`}
      className={cn(SETTINGS_GRID, "min-h-16 border-t border-border px-4 py-2.5", (overridden || row.was) && "bg-warning/5")}
    >
      <span role="cell" className="text-sm text-foreground/80">{row.label}</span>
      <div role="cell" className="flex min-w-0 flex-col gap-1">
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
            <span className="text-sm font-medium [overflow-wrap:anywhere]">{row.value}</span>
          </div>
        )}
        {row.was ? (
          <span className="text-xs text-muted-foreground">
            {t("printSettings.file")} <s>{row.was}</s>
          </span>
        ) : null}
        {row.note ? <span className="text-xs text-muted-foreground">{row.note}</span> : null}
        {row.alert ? (
          <span role="alert" className="text-xs font-medium text-destructive">{row.alert}</span>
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
          <span className="box-border flex h-9 w-24 items-center justify-center text-xs text-muted-foreground">
            {t("printSettings.locked")}
          </span>
        ) : overridden ? (
          <button
            type="button"
            onClick={row.reset}
            aria-label={t("printSettings.resetRow", { name: row.label })}
            className="box-border h-9 w-24 rounded-lg border border-warning/50 bg-warning/10 text-sm text-warning transition-colors hover:bg-warning/20"
          >
            {t("printSettings.reset")}
          </button>
        ) : (
          <button
            type="button"
            onClick={row.override}
            aria-label={t("printSettings.overrideRow", { name: row.label })}
            className="box-border h-9 w-24 rounded-lg border border-input bg-transparent text-sm transition-colors hover:bg-muted"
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

function buildRows(p: PrintSettingsPanelProps, t: T): Row[] {
  const { base, embedded, recipe, overrides: ov, onOverrides } = p;
  const s = embedded?.settings ?? null;
  const rows: Row[] = [];
  const editable = base !== "sliced";
  const set = (patch: Partial<SettingOverrides>) => onOverrides({ ...ov, ...patch });
  const drop = (...keys: (keyof SettingOverrides)[]) => {
    const next = { ...ov };
    for (const k of keys) delete next[k];
    onOverrides(next);
  };
  const baseSource: Source = base === "recipe" ? "recipe" : "file";

  // Printer + process preset: never overridable.
  const printerValue = base === "recipe" ? recipe?.printer_profile_name : embedded?.printer_settings_id;
  if (printerValue) {
    rows.push({
      key: "printer",
      label: t("printSettings.printer"),
      value: printerValue,
      source: baseSource,
      locked: true,
      note: p.printerBlock ? undefined : p.printerName ? t("printSettings.matchesPrinter") : undefined,
      alert: p.printerBlock ?? undefined,
    });
  }
  const processValue = base === "recipe" ? recipe?.process_profile_name : embedded?.print_settings_id;
  if (processValue) {
    rows.push({
      key: "process",
      label: t("printSettings.process"),
      value: processValue,
      was: base === "recipe" && embedded?.print_settings_id && embedded.print_settings_id !== processValue ? embedded.print_settings_id : undefined,
      source: baseSource,
      locked: true,
    });
  }

  // Filament per slot.
  const slots: EmbeddedFilament[] = embedded?.filaments ?? [];
  slots.forEach((f, i) => {
    const key = `filament-${f.slot}`;
    const chosenId = ov.filament_profile_ids?.[String(f.slot)];
    const chosen = chosenId != null ? p.filamentOptions?.find((o) => o.profileId === chosenId) : undefined;
    const recipeName = base === "recipe" ? p.recipeFilaments?.[i] ?? null : null;
    const baseName = base === "recipe" ? recipeName : f.settings_id;
    if (!baseName && chosenId == null) return;
    const overridden = chosenId != null;
    const label = slots.length > 1 ? t("printSettings.filamentN", { n: i + 1 }) : t("printSettings.filament");
    const profileDiffers = overridden && chosen != null && chosen.label !== f.settings_id;
    const row: Row = {
      key,
      label,
      value: overridden ? chosen?.label ?? `#${chosenId}` : baseName ?? "",
      swatch: overridden ? chosen?.colour ?? null : f.colour ?? null,
      was: overridden ? f.settings_id ?? undefined : base === "recipe" && baseName !== f.settings_id ? f.settings_id ?? undefined : undefined,
      note: overridden
        ? [chosen?.note, profileDiffers ? t("printSettings.reslices") : null].filter(Boolean).join(" · ") || undefined
        : undefined,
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

  // Process settings. A recipe only knows its layer height.
  const numberRow = (
    key: "layer_height" | "wall_loops" | "top_shell_layers" | "bottom_shell_layers",
    label: string,
    fileVal: number | null | undefined,
    recipeVal: number | null | undefined,
    fmt: (n: number) => string,
    cfg: { min: number; max: number; step: number; suffix?: string },
  ) => {
    const baseVal = base === "recipe" ? recipeVal : fileVal;
    const overridden = ov[key] !== undefined;
    if (baseVal == null && !overridden) return;
    const shown = overridden ? (ov[key] as number) : (baseVal as number);
    const wasVal = overridden ? fileVal : base === "recipe" && fileVal != null && fileVal !== recipeVal ? fileVal : null;
    const row: Row = {
      key,
      label,
      value: fmt(shown),
      was: wasVal != null ? fmt(wasVal) : undefined,
      source: overridden ? "override" : baseSource,
    };
    if (editable) {
      row.override = () => set({ [key]: shown });
      row.reset = () => drop(key);
      row.editor = () => (
        <NumberEditor label={label} value={shown} onChange={(n) => set({ [key]: n })} {...cfg} />
      );
    }
    rows.push(row);
  };
  numberRow("layer_height", t("printSettings.layer"), s?.layer_height ?? embedded?.layer_height, recipe?.process_layer_height_mm, layerLabel, { min: 0.04, max: 1, step: 0.01, suffix: "mm" });

  // Infill density ("15%").
  const pct = (v: string | null | undefined) => (v ? Number.parseFloat(v) : null);
  if (base !== "recipe" || ov.sparse_infill_density !== undefined) {
    const fileVal = s?.sparse_infill_density ?? null;
    const overridden = ov.sparse_infill_density !== undefined;
    if (fileVal || overridden) {
      const shown = overridden ? (ov.sparse_infill_density as string) : (fileVal as string);
      rows.push({
        key: "infill",
        label: t("printSettings.infill"),
        value: shown,
        was: overridden && fileVal ? fileVal : undefined,
        source: overridden ? "override" : baseSource,
        ...(editable
          ? {
              override: () => set({ sparse_infill_density: shown }),
              reset: () => drop("sparse_infill_density"),
              editor: () => (
                <NumberEditor
                  label={t("printSettings.infill")}
                  value={pct(shown) ?? 0}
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
    label: string,
    options: Option[],
    fileVal: string | null | undefined,
  ) => {
    if (base === "recipe" && ov[key] === undefined) return;
    const overridden = ov[key] !== undefined;
    if (!fileVal && !overridden) return;
    const shown = overridden ? (ov[key] as string) : (fileVal as string);
    rows.push({
      key: rowKey,
      label,
      value: optionLabel(options, shown),
      was: overridden && fileVal ? optionLabel(options, fileVal) : undefined,
      source: overridden ? "override" : baseSource,
      ...(editable
        ? {
            override: () => set({ [key]: shown }),
            reset: () => drop(key),
            editor: () => <OptionEditor label={label} value={shown} options={options} onChange={(v) => set({ [key]: v })} />,
          }
        : {}),
    });
  };
  choiceRow("sparse_infill_pattern", "pattern", t("printSettings.pattern"), PATTERNS, s?.sparse_infill_pattern);

  if (base !== "recipe") {
    numberRow("wall_loops", t("printSettings.walls"), s?.wall_loops, null, String, { min: 1, max: 20, step: 1 });
    // Top/Bottom shells: one row, two layer counts.
    const top = ov.top_shell_layers ?? s?.top_shell_layers;
    const bottom = ov.bottom_shell_layers ?? s?.bottom_shell_layers;
    const shellOv = ov.top_shell_layers !== undefined || ov.bottom_shell_layers !== undefined;
    if (top != null && bottom != null) {
      rows.push({
        key: "shells",
        label: t("printSettings.shells"),
        value: `${top} / ${bottom}`,
        was: shellOv && s?.top_shell_layers != null ? `${s.top_shell_layers} / ${s.bottom_shell_layers}` : undefined,
        source: shellOv ? "override" : baseSource,
        ...(editable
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
    // Supports: on/off + type.
    const enabled = ov.enable_support ?? s?.enable_support;
    const type = ov.support_type ?? s?.support_type;
    const supOv = ov.enable_support !== undefined || ov.support_type !== undefined;
    if (enabled != null) {
      rows.push({
        key: "supports",
        label: t("printSettings.supports"),
        value: supportLabel(enabled, type),
        was: supOv && s?.enable_support != null ? supportLabel(s.enable_support, s.support_type) : undefined,
        source: supOv ? "override" : baseSource,
        ...(editable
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
    choiceRow("brim_type", "brim", t("printSettings.brim"), BRIMS, s?.brim_type);
  }
  return rows;
}

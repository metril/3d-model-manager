/** Pure helpers behind `PrintSettingsPanel`: option lists, value labels,
 * the printer/nozzle mismatch check, and request-body assembly. */
import type { EmbeddedSettings } from "@/api/slicing";
import type { SettingOverrides, SettingsBaseKind } from "@/api/types";

export type SettingsBase = SettingsBaseKind | "sliced";

export interface Option {
  value: string;
  label: string;
}

export const PATTERNS: Option[] = [
  ["grid", "Grid"],
  ["gyroid", "Gyroid"],
  ["honeycomb", "Honeycomb"],
  ["cubic", "Cubic"],
  ["adaptivecubic", "Adaptive cubic"],
  ["line", "Line"],
  ["zig-zag", "Rectilinear"],
  ["triangles", "Triangles"],
  ["concentric", "Concentric"],
  ["lightning", "Lightning"],
].map(([value, label]) => ({ value, label }));

export const BRIMS: Option[] = [
  ["auto_brim", "Auto"],
  ["brim_ears", "Mouse ears"],
  ["outer_only", "Outer only"],
  ["inner_only", "Inner only"],
  ["outer_and_inner", "Outer and inner"],
  ["no_brim", "None"],
].map(([value, label]) => ({ value, label }));

export const SUPPORT_TYPES: Option[] = [
  ["normal(auto)", "Normal (auto)"],
  ["tree(auto)", "Tree (auto)"],
  ["normal(manual)", "Normal (manual)"],
  ["tree(manual)", "Tree (manual)"],
].map(([value, label]) => ({ value, label }));

/** Known options plus the current value when it is not one of them. */
export function withCurrent(options: Option[], current: string | null | undefined): Option[] {
  return current && !options.some((o) => o.value === current) ? [...options, { value: current, label: current }] : options;
}

export function optionLabel(options: Option[], value: string | null | undefined): string {
  if (!value) return "";
  return options.find((o) => o.value === value)?.label ?? value;
}

export function layerLabel(n: number): string {
  return `${Number(n.toFixed(3))} mm`;
}

export function supportLabel(enabled: boolean | null | undefined, type: string | null | undefined): string {
  if (enabled == null) return "";
  if (!enabled) return "Off";
  const typeLabel = optionLabel(SUPPORT_TYPES, type);
  return typeLabel ? `On · ${typeLabel}` : "On";
}

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");

/** A reason the file cannot be sliced for `printer`, or null. Blocking: the
 * server refuses the same cases, so surface it before the click. */
export function printerBlock(
  embedded: EmbeddedSettings | null | undefined,
  printer: { model?: string | null; nozzle_mm?: number | null } | null | undefined,
): string | null {
  if (!embedded || !printer) return null;
  if (embedded.nozzle_mm != null && printer.nozzle_mm != null && Math.abs(embedded.nozzle_mm - printer.nozzle_mm) > 0.001) {
    return `File is set up for a ${embedded.nozzle_mm} mm nozzle, the printer has ${printer.nozzle_mm} mm.`;
  }
  const file = embedded.printer_settings_id ? norm(embedded.printer_settings_id) : "";
  const model = printer.model ? norm(printer.model) : "";
  if (file && model && !file.includes(model) && !model.includes(file)) {
    return `File was made for ${embedded.printer_settings_id}, not ${printer.model}.`;
  }
  return null;
}

/** Drops empty filament maps so the body carries nothing it does not need. */
export function cleanOverrides(o: SettingOverrides): SettingOverrides | undefined {
  const out: SettingOverrides = { ...o };
  if (out.filament_profile_ids && Object.keys(out.filament_profile_ids).length === 0) delete out.filament_profile_ids;
  return Object.keys(out).length > 0 ? out : undefined;
}

/** `base` / `overrides` / `recipe_id` body fragment for every slice request. */
export function sliceFields(
  base: SettingsBase,
  recipeId: number | null,
  overrides: SettingOverrides,
): { base?: SettingsBaseKind; recipe_id?: number; overrides?: SettingOverrides } {
  if (base === "sliced") return {};
  const ov = cleanOverrides(overrides);
  return {
    base,
    ...(base === "recipe" && recipeId != null ? { recipe_id: recipeId } : {}),
    ...(ov ? { overrides: ov } : {}),
  };
}

/** Number of overridden settings (a supports pair counts once). */
export function overrideCount(o: SettingOverrides): number {
  let n = 0;
  for (const k of ["layer_height", "sparse_infill_density", "sparse_infill_pattern", "wall_loops", "top_shell_layers", "bottom_shell_layers", "brim_type"] as const) {
    if (o[k] !== undefined) n++;
  }
  if (o.enable_support !== undefined || o.support_type !== undefined) n++;
  n += Object.keys(o.filament_profile_ids ?? {}).length;
  return n;
}

/** "Layer height 0.12 mm", "Infill density 40%", ... one line per override. */
export function describeOverrides(o: SettingOverrides): string[] {
  const out: string[] = [];
  if (o.layer_height !== undefined) out.push(`Layer height ${o.layer_height} mm`);
  if (o.sparse_infill_density !== undefined) out.push(`Infill density ${o.sparse_infill_density}`);
  if (o.sparse_infill_pattern !== undefined) out.push(`Infill pattern ${optionLabel(PATTERNS, o.sparse_infill_pattern)}`);
  if (o.wall_loops !== undefined) out.push(`Wall loops ${o.wall_loops}`);
  if (o.top_shell_layers !== undefined) out.push(`Top shells ${o.top_shell_layers}`);
  if (o.bottom_shell_layers !== undefined) out.push(`Bottom shells ${o.bottom_shell_layers}`);
  if (o.enable_support !== undefined || o.support_type !== undefined) out.push(`Supports ${supportLabel(o.enable_support ?? true, o.support_type)}`);
  if (o.brim_type !== undefined) out.push(`Brim ${optionLabel(BRIMS, o.brim_type)}`);
  const f = Object.keys(o.filament_profile_ids ?? {}).length;
  if (f > 0) out.push(`Filament profile changed on ${f} slot${f === 1 ? "" : "s"}`);
  return out;
}

/**
 * Pure logic behind the profile editor (E2): value <-> text, draft edits and the PATCH body,
 * the compatible printers/process "all" switches, and the compare table filter.
 * Orca stores every value as a string or an array of strings; that shape is kept.
 */
import type {
  ProfileCompareRow,
  ProfileSectionMap,
  ProfileSetting,
  ProfileSettingsPatch,
  SettingValue,
} from "@/api/types";

// -- values -------------------------------------------------------------------------------

type Scalar = string | number | boolean;

export function sameValue(a: unknown, b: unknown): boolean {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

const isScalar = (v: unknown): v is Scalar => ["string", "number", "boolean"].includes(typeof v);

/** Orca's "not overridden" marker for filament setting overrides. */
export function isNil(v: SettingValue | null | undefined): boolean {
  if (v == null) return true;
  if (Array.isArray(v)) return v.length > 0 && v.every((x) => x === "nil");
  return v === "nil";
}

/** Text shown in a field, or null when the value can't be edited as text (nested arrays). */
export function valueToText(v: SettingValue | null | undefined): string | null {
  if (v == null) return "";
  if (Array.isArray(v)) return (v as unknown[]).every(isScalar) ? v.join(", ") : null;
  return String(v);
}

export function isTextEditable(v: SettingValue | null | undefined): boolean {
  return valueToText(v) !== null;
}

function castLike(orig: unknown, text: string): Scalar {
  if (typeof orig === "number") {
    const n = Number(text);
    return text.trim() !== "" && Number.isFinite(n) ? n : text;
  }
  if (typeof orig === "boolean") return text === "true";
  return text;
}

/**
 * New value for `text`, keeping the original's shape. A single-element array edits
 * element-wise; a multi-element scalar array as one comma-joined field; undefined = read-only.
 */
export function textToValue(orig: SettingValue, text: string): SettingValue | undefined {
  if (!isTextEditable(orig)) return undefined;
  if (!Array.isArray(orig)) return castLike(orig, text);
  if (orig.length <= 1) return [castLike(orig[0], text)];
  return text.split(",").map((p, i) => castLike(orig[i], p.trim()));
}

const BOOL_KEY =
  /^(enable_|activate_|slow_down_for_layer_cooling|reduce_fan_stop_start_freq|wipe$|retract_when_changing_layer|filament_(soluble|is_support|wipe|retract_when_changing_layer|adaptive_volumetric_speed|multitool_ramming)$)/;

/** Switch-typed setting: a known boolean key holding "0"/"1" (or a real boolean). */
export function isBoolSetting(key: string, v: SettingValue): boolean {
  const first = Array.isArray(v) ? v[0] : v;
  if (typeof first === "boolean") return true;
  return BOOL_KEY.test(key) && (first === "0" || first === "1" || first === 0 || first === 1);
}

export function boolOf(v: SettingValue): boolean {
  const first = Array.isArray(v) ? v[0] : v;
  return first === true || first === "1" || first === 1;
}

export function boolToValue(orig: SettingValue, on: boolean): SettingValue {
  const first = Array.isArray(orig) ? orig[0] : orig;
  const out = typeof first === "boolean" ? on : typeof first === "number" ? (on ? 1 : 0) : on ? "1" : "0";
  return Array.isArray(orig) ? [out] : out;
}

export const isGcodeKey = (key: string) => /gcode/.test(key);
export const isNotesKey = (key: string) => /(^|_)notes?$/.test(key);
export const isColourKey = (key: string) => /colou?r$/.test(key);

export function isNumericText(text: string): boolean {
  return /^-?\d+(\.\d+)?%?$/.test(text.trim());
}

export function humanize(key: string): string {
  const s = key.replace(/^filament_/, "").replace(/_/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Best-effort unit from the setting key (the backend sends none). */
export function unitFor(key: string): string | null {
  if (/hrc/i.test(key)) return null;
  if (/temp(erature)?s?(_|$)/.test(key)) return "°C";
  if (/fan.*speed|overhang_fan_threshold/.test(key)) return "%";
  if (/volumetric_speed/.test(key)) return "mm³/s";
  if (/speed/.test(key)) return "mm/s";
  if (/(^|_)(time|delay)(_|$)/.test(key)) return "s";
  if (/length|distance|height|width|z_hop$|diameter|travel/.test(key)) return "mm";
  if (/density/.test(key)) return "g/cm³";
  return null;
}

// -- draft --------------------------------------------------------------------------------

export interface Draft {
  set: Record<string, SettingValue>;
  reset: string[];
}

export const emptyDraft: Draft = { set: {}, reset: [] };

export function draftCount(d: Draft): number {
  return Object.keys(d.set).length + d.reset.length;
}

/** The value a row shows: a pending reset shows the parent's, a pending edit its edit. */
export function currentValue(key: string, s: ProfileSetting, d: Draft): SettingValue {
  if (d.reset.includes(key)) return s.parent_value ?? s.value;
  return key in d.set ? d.set[key] : s.value;
}

/** Differs from the parent (always false for a profile that inherits nothing). */
export function isChangedFromParent(key: string, s: ProfileSetting, d: Draft, hasParent: boolean): boolean {
  return hasParent && !sameValue(currentValue(key, s, d), s.parent_value);
}

export function editKey(d: Draft, key: string, value: SettingValue, saved: ProfileSetting): Draft {
  const set = { ...d.set };
  const reset = d.reset.filter((k) => k !== key);
  if (sameValue(value, saved.value)) delete set[key];
  else set[key] = value;
  return { set, reset };
}

export function resetKey(d: Draft, key: string, saved: ProfileSetting): Draft {
  const set = { ...d.set };
  delete set[key];
  const reset = saved.changed && !d.reset.includes(key) ? [...d.reset, key] : d.reset;
  return { set, reset };
}

/** PATCH / save-as body from the draft (empty lists omitted). */
export function buildPatch(d: Draft): ProfileSettingsPatch {
  const patch: ProfileSettingsPatch = {};
  if (Object.keys(d.set).length) patch.set = d.set;
  if (d.reset.length) patch.reset = d.reset;
  return patch;
}

export function changedKeys(settings: Record<string, ProfileSetting>, d: Draft, hasParent: boolean): Set<string> {
  const out = new Set<string>();
  for (const [k, s] of Object.entries(settings)) if (isChangedFromParent(k, s, d, hasParent)) out.add(k);
  return out;
}

// -- sections -----------------------------------------------------------------------------

export interface Card {
  group: string;
  keys: string[];
}

/** Tabs in display order. Dependencies always shows; Other only when there are unmapped keys. */
export function tabsOf(sections: ProfileSectionMap[], settings: Record<string, ProfileSetting>): string[] {
  const tabs: string[] = [];
  for (const sec of sections) {
    const has = sec.tab === "Dependencies" || sec.keys.some((k) => k in settings);
    if (has && !tabs.includes(sec.tab)) tabs.push(sec.tab);
  }
  if (Object.values(settings).some((s) => s.tab === "Other")) tabs.push("Other");
  return tabs;
}

/** Cards of one tab: the keys of each group that exist in the profile. */
export function cardsOf(tab: string, sections: ProfileSectionMap[], settings: Record<string, ProfileSetting>): Card[] {
  if (tab === "Other") {
    const keys = Object.keys(settings)
      .filter((k) => settings[k].tab === "Other")
      .sort();
    return keys.length ? [{ group: "Other", keys }] : [];
  }
  const cards: Card[] = [];
  for (const sec of sections) {
    if (sec.tab !== tab) continue;
    const keys = sec.keys.filter((k) => k in settings);
    if (keys.length || tab === "Dependencies") cards.push({ group: sec.group, keys });
  }
  return cards;
}

/** "<x>_initial_layer" + "<x>" siblings become one first/other layers row. */
export function pairUp(keys: string[]): { pairs: [string, string][]; rest: string[] } {
  const set = new Set(keys);
  const pairs: [string, string][] = [];
  const used = new Set<string>();
  for (const k of keys) {
    if (!k.endsWith("_initial_layer")) continue;
    const base = k.slice(0, -"_initial_layer".length);
    if (set.has(base)) {
      pairs.push([k, base]);
      used.add(k).add(base);
    }
  }
  return { pairs, rest: keys.filter((k) => !used.has(k)) };
}

export function matchesQuery(key: string, q: string): boolean {
  const n = q.trim().toLowerCase();
  return !n || key.toLowerCase().includes(n) || humanize(key).toLowerCase().includes(n);
}

// -- dependencies (compatible printers / process profiles) --------------------------------

export interface DepsState {
  all: boolean;
  /** Remembered selection; kept while `all` is on so turning it off restores it. */
  selected: string[];
}

/** `[]` (or absent) means "all", exactly as Orca reads compatible_printers. */
export function initDeps(value: SettingValue | null | undefined): DepsState {
  const list = Array.isArray(value) ? value.map(String) : [];
  return { all: list.length === 0, selected: list };
}

/** Turning "All" off restores the previous selection, or `fallback` (the current printer). */
export function toggleAll(s: DepsState, on: boolean, fallback?: string): DepsState {
  if (on) return { ...s, all: true };
  return { all: false, selected: s.selected.length || !fallback ? s.selected : [fallback] };
}

/** The last ticked entry can't be unticked while "All" is off. */
export function isLastLocked(s: DepsState, name: string): boolean {
  return !s.all && s.selected.length === 1 && s.selected[0] === name;
}

export function toggleItem(s: DepsState, name: string): DepsState {
  if (s.all) return s;
  if (s.selected.includes(name)) {
    return isLastLocked(s, name) ? s : { ...s, selected: s.selected.filter((n) => n !== name) };
  }
  return { ...s, selected: [...s.selected, name] };
}

/** What to save: `[]` when "All" is on. */
export function depsValue(s: DepsState): string[] {
  return s.all ? [] : s.selected;
}

/** Orca names filament/process presets "<name> @ <printer>": the printer part is the current one. */
export function guessCurrentPrinter(profileName: string, printerNames: string[]): string | undefined {
  const at = profileName.lastIndexOf(" @ ");
  const tail = at >= 0 ? profileName.slice(at + 3).trim() : "";
  return printerNames.find((n) => n === tail) ?? printerNames[0];
}

// -- compare ------------------------------------------------------------------------------

/** Rows where any other column differs from the edited profile's (draft-aware) value. */
export function onlyDifferences(
  rows: ProfileCompareRow[],
  thisId: number,
  thisValue: (row: ProfileCompareRow) => SettingValue | null,
): ProfileCompareRow[] {
  return rows.filter((row) => {
    const mine = thisValue(row);
    return Object.entries(row.values).some(([id, v]) => Number(id) !== thisId && !sameValue(v, mine));
  });
}

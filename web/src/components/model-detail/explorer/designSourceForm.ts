/** The dialog's text state and its conversion to and from the API record. */
import type { DesignSource, DesignSourceFields, SourceValue } from "@/api/designSources";

export interface PairRow {
  id: number;
  name: string;
  value: string;
  /** As loaded, so an untouched number or boolean keeps its type. */
  original?: SourceValue;
}

export interface LinkRow {
  id: number;
  path: string;
  part: string;
}

export interface FormState {
  tool: string;
  toolVersion: string;
  designName: string;
  url: string;
  units: string;
  notes: string;
  parameters: PairRow[];
  extra: PairRow[];
  links: LinkRow[];
}

let lastId = 0;
export const rowId = () => ++lastId;

const pairs = (values: Record<string, SourceValue>): PairRow[] =>
  Object.entries(values).map(([name, value]) => ({ id: rowId(), name, value: String(value), original: value }));

export function toForm(source: DesignSource | null): FormState {
  return {
    tool: source?.tool ?? "",
    toolVersion: source?.tool_version ?? "",
    designName: source?.design_name ?? "",
    url: source?.url ?? "",
    units: source?.units ?? "",
    notes: source?.notes ?? "",
    parameters: pairs(source?.parameters ?? {}),
    extra: pairs(source?.extra ?? {}),
    links: (source?.links ?? []).map((l) => ({ id: rowId(), path: l.path, part: l.part ?? "" })),
  };
}

const filled = (rows: PairRow[]) => rows.filter((r) => r.name.trim() !== "" || r.value !== "");

export type FormError = "url" | "noName" | "duplicateName" | "noFile";

export function formError(form: FormState): FormError | null {
  const url = form.url.trim();
  if (url && !/^https:\/\/[^/\s]/i.test(url)) return "url";
  for (const rows of [form.parameters, form.extra]) {
    const names = filled(rows).map((r) => r.name.trim());
    if (names.includes("")) return "noName";
    if (new Set(names).size !== names.length) return "duplicateName";
  }
  return form.links.some((l) => !l.path) ? "noFile" : null;
}

const record = (rows: PairRow[]) =>
  Object.fromEntries(
    filled(rows).map((r) => [r.name.trim(), r.original !== undefined && String(r.original) === r.value ? r.original : r.value]),
  );

export function toFields(form: FormState): DesignSourceFields {
  const text = (v: string) => v.trim() || null;
  return {
    tool: text(form.tool),
    tool_version: text(form.toolVersion),
    design_name: text(form.designName),
    url: text(form.url),
    units: form.units || null,
    notes: form.notes,
    parameters: record(form.parameters),
    extra: record(form.extra),
    links: form.links.map((l) => ({ path: l.path, part: l.part || null })),
  };
}

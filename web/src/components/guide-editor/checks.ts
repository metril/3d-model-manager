/** The guide's warnings, recomputed for the draft as `services/guides.py` does,
 * and what would make the server refuse a save. */
import type { GuideOut, GuideWarning } from "@/api/types";
import { itemName, placedCounts, refKey, stepsOf, type Draft, type FillComponent } from "./draft";

export interface Where {
  section?: string;
  step?: string;
  action?: string;
  part?: string;
  item?: string;
  note?: string;
  tool?: string;
}

export interface Warning {
  code: GuideWarning["code"];
  where: Where;
  name?: string;
  listed?: number;
  used?: number;
}

export function draftWarnings(
  draft: Draft,
  components: (FillComponent & { id: string })[],
  files: ReadonlySet<string>,
  saved?: GuideOut | null,
): Warning[] {
  const out: Warning[] = [];
  const byId = new Map(components.map((c) => [c.id, c]));
  const listed = new Set<string>();
  const used = new Map<string, number>();
  const named = new Set<string>();
  for (const section of draft.sections) {
    for (const step of section.steps) {
      const where = { section: section.id, step: step.id };
      for (const use of step.parts) listed.add(use.part);
      for (const use of step.hardware) used.set(use.item, (used.get(use.item) ?? 0) + use.quantity);
      for (const photo of step.photos) {
        if (!files.has(photo.path)) out.push({ code: "photo_missing", where, name: photo.path });
      }
      for (const action of step.actions) {
        for (const entry of [...action.adds, ...action.moves]) {
          named.add(entry.component);
          const component = byId.get(entry.component);
          const count = component?.placements?.length || 0;
          if (components.length && (!component || entry.placements?.some((p) => p >= Math.max(1, count)))) {
            out.push({ code: "component_missing", where: { ...where, action: action.id }, name: entry.component });
          }
        }
      }
    }
  }
  const hasSteps = stepsOf(draft).length > 0;
  const usedRefs = new Set([...named].flatMap((id) => (byId.has(id) ? [refKey(byId.get(id)!.ref)] : [])));
  const placed = placedCounts(components);
  const wanted = new Map<string, number>();
  for (const part of draft.parts) wanted.set(refKey(part.ref), (wanted.get(refKey(part.ref)) ?? 0) + part.quantity);
  for (const part of draft.parts) {
    const key = refKey(part.ref);
    const where = { part: part.id };
    // Only the server knows whether a file changed: its last answer, while the ref holds.
    const status = saved?.parts.find((p) => p.id === part.id && refKey(p.ref) === key)?.status;
    if (status === "missing") out.push({ code: "file_missing", where, name: part.name });
    if (status === "changed" && !draft.accept_changed) out.push({ code: "file_changed", where, name: part.name });
    if (hasSteps && !listed.has(part.id) && !usedRefs.has(key)) out.push({ code: "part_unused", where, name: part.name });
    const total = wanted.get(key);
    wanted.delete(key); // once per ref
    const count = placed.get(key)?.count;
    if (total !== undefined && count !== undefined && count !== total) {
      out.push({ code: "part_count", where, name: part.name, listed: total, used: count });
    }
  }
  if (!hasSteps) return out;
  for (const item of draft.items) {
    const total = used.get(item.id);
    const where = { item: item.id };
    if (total === undefined) out.push({ code: "item_unused", where, name: itemName(item) });
    else if (Math.abs(total - item.quantity) > 1e-9) {
      out.push({ code: "item_count", where, name: itemName(item), listed: item.quantity, used: round(total) });
    }
  }
  for (const c of components) {
    if (!named.has(c.id)) out.push({ code: "component_unused", where: {}, name: c.name });
  }
  return out;
}

const round = (n: number) => Math.round(n * 1e6) / 1e6;

/** Sets the listed quantity to what the assembly places or the steps use. */
export function applyCount(draft: Draft, warning: Warning): Draft {
  const { used, where } = warning;
  if (used === undefined) return draft;
  if (warning.code === "item_count") {
    return { ...draft, items: draft.items.map((i) => (i.id === where.item ? { ...i, quantity: used } : i)) };
  }
  const part = draft.parts.find((p) => p.id === where.part);
  if (!part) return draft;
  // Parts sharing the ref keep their share; the named one takes the difference.
  const others = draft.parts
    .filter((p) => p.id !== part.id && refKey(p.ref) === refKey(part.ref))
    .reduce((n, p) => n + p.quantity, 0);
  return { ...draft, parts: draft.parts.map((p) => (p.id === part.id ? { ...p, quantity: Math.max(1, used - others) } : p)) };
}

export type ProblemCode = "sectionTitle" | "stepTitle" | "actionText" | "partName" | "itemName" | "toolName" | "noteTitle";

/** Empty required text. */
export function draftProblems(draft: Draft): { code: ProblemCode; where: Where }[] {
  const out: { code: ProblemCode; where: Where }[] = [];
  const need = (value: string | null | undefined, code: ProblemCode, where: Where) => {
    if (!value?.trim()) out.push({ code, where });
  };
  for (const section of draft.sections) {
    need(section.title, "sectionTitle", { section: section.id });
    for (const step of section.steps) {
      const where = { section: section.id, step: step.id };
      need(step.title, "stepTitle", where);
      for (const action of step.actions) need(action.text, "actionText", { ...where, action: action.id });
    }
  }
  for (const p of draft.parts) need(p.name, "partName", { part: p.id });
  for (const i of draft.items) if (i.hardware_id == null) need(i.name, "itemName", { item: i.id });
  for (const t of draft.tools) need(t.name, "toolName", { tool: t.id });
  for (const n of draft.notes) need(n.title, "noteTitle", { note: n.id });
  return out;
}

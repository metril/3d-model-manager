/** The warnings the draft can count for itself, from the step summaries (the
 * rest come from the server), and what would make the server refuse a save. */
import type { GuideOutline, GuidePart, GuideWarning } from "@/api/types";
import { itemName, placedCounts, refKey, removeEntry, type Draft, type FillComponent, type View } from "./draft";

export interface Where {
  section?: string;
  step?: string;
  action?: string;
  part?: string;
  item?: string;
  note?: string;
  tool?: string;
}

export interface Count {
  code: Extract<GuideWarning["code"], "part_count" | "item_count">;
  where: Where;
  name: string;
  listed: number;
  used: number;
}

export function countWarnings(draft: Draft, view: View, components: FillComponent[]): Count[] {
  const out: Count[] = [];
  const placed = placedCounts(components);
  const wanted = new Map<string, number>();
  for (const part of draft.parts) wanted.set(refKey(part.ref), (wanted.get(refKey(part.ref)) ?? 0) + part.quantity);
  for (const part of draft.parts) {
    const key = refKey(part.ref);
    const total = wanted.get(key);
    wanted.delete(key); // once per ref
    const count = placed.get(key)?.count;
    if (total !== undefined && count !== undefined && count !== total) {
      out.push({ code: "part_count", where: { part: part.id }, name: part.name, listed: total, used: count });
    }
  }
  if (!view.steps.length) return out;
  const used = new Map<string, number>();
  for (const step of view.steps)
    for (const use of step.hardware) used.set(use.item, (used.get(use.item) ?? 0) + use.quantity);
  for (const item of draft.items) {
    const total = used.get(item.id);
    if (total !== undefined && Math.abs(total - item.quantity) > 1e-9) {
      const where = { item: item.id };
      out.push({ code: "item_count", where, name: itemName(item), listed: item.quantity, used: round(total) });
    }
  }
  return out;
}

const round = (n: number) => Math.round(n * 1e6) / 1e6;

/** Sets the listed quantity to what the assembly places or the steps use. */
export function applyCount(draft: Draft, warning: Count): Draft {
  const { used, where } = warning;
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

/** Empty required text. Only changed steps can have one. */
export function draftProblems(draft: Draft): { code: ProblemCode; where: Where }[] {
  const out: { code: ProblemCode; where: Where }[] = [];
  const need = (value: string | null | undefined, code: ProblemCode, where: Where) => {
    if (!value?.trim()) out.push({ code, where });
  };
  for (const section of draft.sections) {
    need(section.title, "sectionTitle", { section: section.id });
    for (const id of section.steps) {
      const step = draft.steps[id];
      if (!step) continue;
      const where = { section: section.id, step: id };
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

export interface Gone {
  kind: "part" | "photo";
  /** The part's id. */
  id?: string;
  name: string;
  path: string;
}

/** Files the draft newly names that the version lacks, which refuses the save. */
export function goneFiles(saved: GuideOutline | null, draft: Draft, files: { rel_path: string }[]): Gone[] {
  const has = new Set(files.map((f) => f.rel_path));
  const ref = (p: GuidePart) => `${p.ref.path}\0${p.ref.part ?? ""}`;
  const parts = new Set(saved?.parts.map(ref));
  const photos = new Set(saved?.sections.flatMap((s) => s.steps.flatMap((x) => x.photos)));
  const out: Gone[] = draft.parts
    .filter((p) => !has.has(p.ref.path) && !parts.has(ref(p)))
    .map((p) => ({ kind: "part", id: p.id, name: p.name, path: p.ref.path }));
  for (const step of Object.values(draft.steps)) {
    for (const { path } of step.photos) {
      if (!has.has(path) && !photos.has(path)) out.push({ kind: "photo", name: step.title, path });
    }
  }
  return out;
}

export function withoutGone(draft: Draft, gone: Gone[]): Draft {
  const out = gone.reduce((d, g) => (g.id ? removeEntry(d, "parts", g.id) : d), draft);
  const paths = new Set(gone.filter((g) => g.kind === "photo").map((g) => g.path));
  const steps = Object.fromEntries(
    Object.entries(out.steps).map(([id, s]) => [id, { ...s, photos: s.photos.filter((p) => !paths.has(p.path)) }]),
  );
  return { ...out, steps };
}

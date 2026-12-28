/**
 * A draft against the guide it was made on: the operations that save it, the
 * outline they leave, and carrying it over to someone else's newer version.
 */
import type { GuideOperation, GuideOutline, GuidePatchOut, GuideStep, GuideStepSummary } from "@/api/types";
import { fromOutline, itemName, itemsIn, stepIn, summaries, type Draft, type DraftSection, type ListKey } from "./draft";

const LISTS: ListKey[] = ["notes", "parts", "items", "tools"];

/** Of `ids`, the most that already stand in the order `rank` gives them. */
function inOrder(ids: string[], rank: ReadonlyMap<string, number>): Set<string> {
  const tails: number[] = [];
  const back: (number | undefined)[] = [];
  ids.forEach((id, i) => {
    const r = rank.get(id);
    if (r === undefined) return;
    let low = 0;
    let high = tails.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (rank.get(ids[tails[middle]])! < r) low = middle + 1;
      else high = middle;
    }
    back[i] = tails[low - 1];
    tails[low] = i;
  });
  const out = new Set<string>();
  for (let i: number | undefined = tails.at(-1); i !== undefined; i = back[i]) out.add(ids[i]);
  return out;
}

const ranks = (ids: string[]) => new Map(ids.map((id, i) => [id, i]));

/** Puts `id` right after `after` (first without one); returns where. */
function insertAfter(list: string[], id: string, after: string | undefined): number {
  const at = after === undefined ? 0 : list.indexOf(after) + 1;
  list.splice(at, 0, id);
  return at;
}

/** How the order of steps differs. */
export function stepChanges(base: DraftSection[], next: DraftSection[]) {
  const was = new Map(base.flatMap((s) => s.steps.map((id) => [id, s.id] as const)));
  const now = new Map(next.flatMap((s) => s.steps.map((id) => [id, s.id] as const)));
  const moved = new Set<string>();
  for (const section of next) {
    const old = base.find((s) => s.id === section.id)?.steps ?? [];
    const stay = inOrder(section.steps, ranks(old));
    for (const id of section.steps) if (was.has(id) && !stay.has(id)) moved.add(id);
  }
  return {
    added: new Set([...now.keys()].filter((id) => !was.has(id))),
    deleted: new Set([...was.keys()].filter((id) => !now.has(id))),
    moved,
  };
}

/** Steps never opened that still use an entry the draft removed: their
 * content has to be read to save without it. */
export function stepsToRewrite(base: Draft, draft: Draft, known: GuideOutline | null): string[] {
  const gone = (key: "parts" | "items") => {
    const kept = new Set(draft[key].map((x) => x.id));
    return new Set(base[key].filter((x) => !kept.has(x.id)).map((x) => x.id));
  };
  const parts = gone("parts");
  const items = gone("items");
  if (!parts.size && !items.size) return [];
  const kept = new Set(draft.sections.flatMap((s) => s.steps));
  return [...summaries(known).values()]
    .filter(
      (s) =>
        kept.has(s.id) &&
        !draft.steps[s.id] &&
        (s.parts.some((u) => parts.has(u.part)) || s.hardware.some((u) => items.has(u.item))),
    )
    .map((s) => s.id);
}

/** The changes that turn `base` into `draft`; `others` are the steps of
 * `stepsToRewrite`. */
export function buildOps(base: Draft, draft: Draft, others: GuideStep[] = []): GuideOperation[] {
  const ops: GuideOperation[] = [];
  const changed = (key: ListKey) => draft[key] !== base[key];
  if (changed("notes")) ops.push({ op: "replace_notes", notes: draft.notes });
  // Accepting changed files is part of a change: the list goes along.
  if (changed("parts") || draft.accept_changed) ops.push({ op: "replace_parts", parts: draft.parts });
  if (changed("items")) ops.push({ op: "replace_items", items: itemsIn(draft.items) });
  if (changed("tools")) ops.push({ op: "replace_tools", tools: draft.tools });

  const edited = new Map<string, GuideStep>();
  for (const step of [...others, ...Object.values(draft.steps)]) edited.set(step.id, stepIn(draft, step));
  const { added, deleted } = stepChanges(base.sections, draft.sections);

  const oldSections = new Map(base.sections.map((s) => [s.id, s]));
  for (const { id, title } of draft.sections) {
    if (oldSections.get(id)?.title !== title) ops.push({ op: "put_section", section: { id, title } });
  }
  for (const id of deleted) ops.push({ op: "delete_step", step: id });

  // The server's order, followed through the changes.
  const sim = new Map(draft.sections.map((s) => [s.id, [] as string[]]));
  for (const s of base.sections) sim.set(s.id, s.steps.filter((id) => !deleted.has(id)));
  const home = new Map([...sim].flatMap(([section, ids]) => ids.map((id) => [id, section] as const)));
  for (const section of draft.sections) {
    const list = sim.get(section.id)!;
    const stay = inOrder(section.steps, ranks(oldSections.get(section.id)?.steps ?? []));
    section.steps.forEach((id, i) => {
      const step = edited.get(id);
      if (stay.has(id)) {
        if (step) ops.push({ op: "put_step", section: section.id, step });
        return;
      }
      const from = home.get(id);
      if (from !== undefined) sim.get(from)!.splice(sim.get(from)!.indexOf(id), 1);
      const position = insertAfter(list, id, section.steps[i - 1]);
      home.set(id, section.id);
      if (added.has(id)) {
        if (step) ops.push({ op: "put_step", section: section.id, step, position });
        return;
      }
      ops.push({ op: "move_step", step: id, section: section.id, position });
      if (step) ops.push({ op: "put_step", section: section.id, step });
    });
  }

  const kept = new Set(draft.sections.map((s) => s.id));
  for (const s of base.sections) if (!kept.has(s.id)) ops.push({ op: "delete_section", section: s.id });
  // New sections were appended; now the order.
  const order = base.sections.filter((s) => kept.has(s.id)).map((s) => s.id);
  order.push(...draft.sections.filter((s) => !oldSections.has(s.id)).map((s) => s.id));
  const wanted = draft.sections.map((s) => s.id);
  const stay = inOrder(wanted, ranks(order));
  wanted.forEach((id, i) => {
    if (stay.has(id)) return;
    order.splice(order.indexOf(id), 1);
    ops.push({ op: "move_section", section: id, position: insertAfter(order, id, wanted[i - 1]) });
  });
  return ops;
}

/** The outline after a save, without reading it again. */
export function applied(outline: GuideOutline | null, draft: Draft, out: GuidePatchOut, canEdit: boolean): GuideOutline {
  const old = summaries(outline);
  const written = new Map<string, GuideStepSummary>(out.steps.map(({ section: _section, ...s }) => [s.id, s]));
  return {
    can_edit: canEdit,
    warning_count: null,
    ...outline,
    revision_id: out.revision_id,
    version: out.version,
    notes: draft.notes,
    parts: draft.parts.map((part) => {
      const was = outline?.parts.find((p) => p.id === part.id);
      return { ...part, status: draft.accept_changed ? "ok" : (was?.status ?? "ok"), file_id: was?.file_id ?? null };
    }),
    items: draft.items.map((item) => ({ ...item, name: itemName(item), hardware: item.hardware ?? null })),
    tools: draft.tools,
    sections: draft.sections.map(({ id, title, steps }) => ({
      id,
      title,
      steps: steps.flatMap((step) => written.get(step) ?? old.get(step) ?? []),
    })),
  };
}

/** A saved guide and its draft, unchanged. */
export interface Base {
  /** `null`: nothing written yet. */
  outline: GuideOutline | null;
  draft: Draft;
  /** The version of someone else's first guide, to be written over. */
  over?: number;
}

export type Choice = "mine" | "theirs";
export interface Conflict {
  id: string;
  title: string;
  /** What happened on each side. */
  mine: "edited" | "deleted";
  theirs: "edited" | "deleted";
}

/** The steps changed both here and in `theirs`. */
export function conflicts(baseOutline: GuideOutline | null, draft: Draft, theirs: GuideOutline | null): Conflict[] {
  // Someone else wrote the first guide: one choice for all of it.
  if (!baseOutline && theirs) return [{ id: "", title: "", mine: "edited", theirs: "edited" }];
  const base = summaries(baseOutline);
  const now = summaries(theirs);
  const { deleted } = stepChanges(fromOutline(baseOutline).sections, draft.sections);
  const out: Conflict[] = [];
  for (const [id, was] of base) {
    const mine = deleted.has(id) ? "deleted" : draft.steps[id] ? "edited" : null;
    const their = !now.has(id) ? "deleted" : now.get(id)!.version !== was.version ? "edited" : null;
    if (!mine || !their || (mine === "deleted" && their === "deleted")) continue;
    out.push({ id, title: draft.steps[id]?.title ?? was.title, mine, theirs: their });
  }
  return out;
}

const same = (a: unknown, b: unknown) => a === b || JSON.stringify(a) === JSON.stringify(b);

/** Their list, with what I changed, added and removed. */
function mergeList<T extends { id: string }>(base: T[], mine: T[], theirs: T[]): T[] {
  if (mine === base) return theirs;
  const was = new Map(base.map((x) => [x.id, x]));
  const now = new Map(mine.map((x) => [x.id, x]));
  const out = theirs
    .filter((x) => !was.has(x.id) || now.has(x.id))
    .map((x) => (now.has(x.id) && !same(now.get(x.id), was.get(x.id)) ? now.get(x.id)! : x));
  const listed = new Set(out.map((x) => x.id));
  return [...out, ...mine.filter((x) => !was.has(x.id) && !listed.has(x.id))];
}

/** The draft made on `baseOutline`, carried over to `theirs`. */
export function rebase(
  baseOutline: GuideOutline | null,
  draft: Draft,
  theirs: GuideOutline | null,
  choices: Record<string, Choice> = {},
  // The drafts of the two, to share their lists.
  base: Draft = fromOutline(baseOutline),
  next: Draft = fromOutline(theirs),
): { base: Draft; draft: Draft } {
  const { added, deleted, moved } = stepChanges(base.sections, draft.sections);
  const out: Draft = { ...next, accept_changed: draft.accept_changed };
  for (const key of LISTS) {
    const merged = mergeList<{ id: string }>(base[key], draft[key], next[key]);
    Object.assign(out, { [key]: merged });
  }

  const present = new Set(next.sections.flatMap((s) => s.steps));
  const steps: Draft["steps"] = {};
  // Steps to put where I have them: new, moved, or brought back.
  const place = new Set(added);
  for (const [id, step] of Object.entries(draft.steps)) {
    if (choices[id] === "theirs") continue;
    steps[id] = step;
    if (!added.has(id) && !present.has(id)) place.add(id);
  }
  for (const id of moved) if (present.has(id) && choices[id] !== "theirs") place.add(id);

  let sections = next.sections.map((s) => ({
    ...s,
    steps: s.steps.filter((id) => !(deleted.has(id) && choices[id] !== "theirs")),
  }));
  const oldTitles = new Map(base.sections.map((s) => [s.id, s.title]));
  const mine = new Map(draft.sections.map((s) => [s.id, s]));
  sections = sections
    // A section I removed stays while it holds their steps.
    .filter((s) => !(oldTitles.has(s.id) && !mine.has(s.id) && !s.steps.length))
    .map((s) => {
      const title = mine.get(s.id)?.title;
      return title !== undefined && title !== oldTitles.get(s.id) ? { ...s, title } : s;
    });
  const mineOrder = draft.sections.map((s) => s.id);
  const known = mineOrder.filter((id) => oldTitles.has(id));
  if (inOrder(known, ranks(base.sections.map((s) => s.id))).size < known.length) {
    const rank = ranks(mineOrder);
    sections.sort((a, b) => (rank.get(a.id) ?? Infinity) - (rank.get(b.id) ?? Infinity));
  }
  mineOrder.forEach((id, i) => {
    const section = mine.get(id)!;
    const needed = !oldTitles.has(id) || section.steps.some((step) => place.has(step));
    if (!needed || sections.some((s) => s.id === id)) return;
    const at = i ? sections.findIndex((s) => s.id === mineOrder[i - 1]) + 1 : 0;
    sections.splice(at, 0, { id, title: section.title, steps: [] });
  });
  for (const section of draft.sections) {
    section.steps.forEach((id, i) => {
      if (!place.has(id)) return;
      sections = sections.map((s) => (s.steps.includes(id) ? { ...s, steps: s.steps.filter((x) => x !== id) } : s));
      const target = sections.find((s) => s.id === section.id)!;
      const list = [...target.steps];
      const before = section.steps.slice(0, i).findLast((x) => list.includes(x));
      insertAfter(list, id, before);
      sections = sections.map((s) => (s === target ? { ...s, steps: list } : s));
    });
  }
  // Unchanged parts of theirs keep their identity, so nothing is sent for them.
  out.sections = same(sections, next.sections) ? next.sections : sections;
  out.steps = steps;
  for (const key of LISTS) if (same(out[key], next[key])) Object.assign(out, { [key]: next[key] });
  const unchanged =
    !Object.keys(steps).length && !out.accept_changed && out.sections === next.sections && LISTS.every((k) => out[k] === next[k]);
  return { base: next, draft: unchanged ? next : out };
}

/**
 * A draft of the undo history, after `sent` was saved as `saved`: the same
 * guide, now told against the saved one. `before` is what the save replaced or
 * deleted, `written` the content it left.
 */
export function carrySaved(
  draft: Draft,
  sent: Draft,
  saved: Draft,
  before: ReadonlyMap<string, GuideStep>,
  written: ReadonlyMap<string, GuideStep>,
): Draft {
  if (draft === sent) return saved;
  const out: Draft = { ...draft, reserved: saved.reserved, steps: {} };
  // Changed files are accepted for good.
  delete out.accept_changed;
  for (const key of LISTS) {
    if (draft[key] === sent[key] || same(draft[key], saved[key])) Object.assign(out, { [key]: saved[key] });
  }
  if (draft.sections === sent.sections || same(draft.sections, saved.sections)) out.sections = saved.sections;
  const unsaved = (step: GuideStep) => {
    const now = written.get(step.id);
    return !now || !same(stepIn(draft, step), now);
  };
  for (const step of Object.values(draft.steps)) if (unsaved(step)) out.steps[step.id] = step;
  const listed = new Set(draft.sections.flatMap((s) => s.steps));
  for (const step of before.values()) {
    if (listed.has(step.id) && !draft.steps[step.id] && unsaved(step)) out.steps[step.id] = step;
  }
  const unchanged =
    !Object.keys(out.steps).length && out.sections === saved.sections && LISTS.every((k) => out[k] === saved[k]);
  return unchanged ? saved : out;
}

/** A draft of the undo history, after someone else's version was taken. Only
 * what can no longer apply is dropped: changes to steps they changed, unless
 * they are kept as `mine`. */
export function carryOver(draft: Draft, from: Base, to: Base, choices: Record<string, Choice> = {}): Draft {
  if (draft === from.draft) return to.draft;
  const was = summaries(from.outline);
  const now = summaries(to.outline);
  const { deleted } = stepChanges(from.draft.sections, draft.sections);
  const steps = { ...draft.steps };
  const picked = { ...choices };
  for (const [id, step] of was) {
    if (choices[id] === "mine" || now.get(id)?.version === step.version) continue;
    delete steps[id];
    if (deleted.has(id)) picked[id] = "theirs";
  }
  const carried = rebase(from.outline, { ...draft, steps }, to.outline, picked, from.draft, to.draft);
  return carried.draft === carried.base ? to.draft : carried.draft;
}

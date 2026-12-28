/**
 * A draft against the guide it was made on: the operations that save it, the
 * outline they leave, and carrying it over to someone else's newer version.
 */
import type { GuideOperation, GuideOutline, GuidePatchOut, GuideStep, GuideStepSummary } from "@/api/types";
import { fromOutline, gonePlaces, itemName, itemsIn, stepIn, summaries, type Draft, type DraftItem, type DraftSection, type ListKey } from "./draft";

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
  const removed = !!draft.removedPlaces?.length;
  if (!parts.size && !items.size && !removed) return [];
  const kept = new Set(draft.sections.flatMap((s) => s.steps));
  const all = [...summaries(known).values()];
  // Which steps move a lost place is not in the summaries: read all that move
  // or add anything.
  const places = removed || all.some((s) => s.placed?.some((u) => items.has(u.item)));
  return all
    .filter(
      (s) =>
        kept.has(s.id) &&
        !draft.steps[s.id] &&
        (s.parts.some((u) => parts.has(u.part)) ||
          s.hardware.some((u) => items.has(u.item)) ||
          !!s.placed?.some((u) => items.has(u.item)) ||
          (places && Object.keys(s.components).length > 0)),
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
  const gone = gonePlaces(draft, [...others, ...Object.values(draft.steps)]);
  for (const step of others) {
    const content = stepIn(draft, step, gone);
    // Read in case it moved a lost place: untouched ones are not sent.
    if (JSON.stringify(content) !== JSON.stringify(step)) edited.set(step.id, content);
  }
  for (const step of Object.values(draft.steps)) edited.set(step.id, stepIn(draft, step, gone));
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
    items: draft.items.map((item) => ({ ...item, name: itemName(item), hardware: item.hardware ?? null, source: item.source ?? null })),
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
  /** A step's id; `list\nid` for a list entry or a section's title; `""` for
   * the whole guide. */
  id: string;
  title: string;
  /** What happened on each side. */
  mine: "edited" | "deleted";
  theirs: "edited" | "deleted";
}

type Entry = { id: string } & Record<string, unknown>;

/** The fields that differ. An item's `hardware` and `source` only follow their ids. */
export const changedFields = (a: object, b: object): string[] =>
  [...new Set([...Object.keys(a), ...Object.keys(b)])].filter(
    (k) => k !== "hardware" && k !== "source" && !same((a as Entry)[k] ?? null, (b as Entry)[k] ?? null),
  );

/** The fields both changed, each to something else. */
export const clashingFields = (base: object, mine: object, theirs: object): string[] => {
  const other = new Set(changedFields(base, theirs));
  const differ = new Set(changedFields(mine, theirs));
  return changedFields(base, mine).filter((k) => other.has(k) && differ.has(k));
};

export const conflictId = (list: ListKey | "sections", id: string) => `${list}\n${id}`;

function entryName(entry: object): string {
  const e = entry as DraftItem & { title?: string };
  return e.title ?? itemName(e);
}

/** The entries of one list that need a choice. */
function listConflicts(key: ListKey, base: Draft, mine: Draft, theirs: Draft): Conflict[] {
  if (mine[key] === base[key]) return [];
  const now = new Map((mine[key] as { id: string }[]).map((x) => [x.id, x]));
  const other = new Map((theirs[key] as { id: string }[]).map((x) => [x.id, x]));
  return (base[key] as { id: string }[]).flatMap((was): Conflict[] => {
    const m = now.get(was.id);
    const their = other.get(was.id);
    const found = (mine: Conflict["mine"], theirs: Conflict["theirs"]) => [
      { id: conflictId(key, was.id), title: entryName(m ?? their ?? was), mine, theirs },
    ];
    if (!m) return their && changedFields(was, their).length ? found("deleted", "edited") : [];
    if (!their) return changedFields(was, m).length ? found("edited", "deleted") : [];
    return clashingFields(was, m, their).length ? found("edited", "edited") : [];
  });
}

/** What was changed both here and in `theirs`. `changed` says which steps they
 * changed, where their versions can't (another model version). */
export function conflicts(
  baseOutline: GuideOutline | null,
  draft: Draft,
  theirs: GuideOutline | null,
  changed?: ReadonlySet<string>,
): Conflict[] {
  // Someone else wrote the first guide: one choice for all of it.
  if (!baseOutline && theirs) return [{ id: "", title: "", mine: "edited", theirs: "edited" }];
  const base = summaries(baseOutline);
  const now = summaries(theirs);
  const was = fromOutline(baseOutline);
  const next = fromOutline(theirs);
  const { deleted } = stepChanges(was.sections, draft.sections);
  const out: Conflict[] = [];
  for (const [id, step] of base) {
    const mine = deleted.has(id) ? "deleted" : draft.steps[id] ? "edited" : null;
    const differs = changed ? changed.has(id) : now.get(id)?.version !== step.version;
    const their = !now.has(id) ? "deleted" : differs ? "edited" : null;
    if (!mine || !their || (mine === "deleted" && their === "deleted")) continue;
    out.push({ id, title: draft.steps[id]?.title ?? step.title, mine, theirs: their });
  }
  // A section's title, or deleting one they renamed or added a step to.
  for (const section of was.sections) {
    const mine = draft.sections.find((s) => s.id === section.id);
    const their = next.sections.find((s) => s.id === section.id);
    const found = (title: string, mine: Conflict["mine"], theirs: Conflict["theirs"]) =>
      out.push({ id: conflictId("sections", section.id), title, mine, theirs });
    const renamed = (s: DraftSection) => s.title !== section.title;
    if (mine && their) {
      if (renamed(mine) && renamed(their) && mine.title !== their.title) found(mine.title, "edited", "edited");
    } else if (their) {
      if (renamed(their) || their.steps.some((id) => !base.has(id))) found(their.title, "deleted", "edited");
    } else if (mine && renamed(mine)) found(mine.title, "edited", "deleted");
  }
  for (const key of LISTS) out.push(...listConflicts(key, was, draft, next));
  return out;
}

const same = (a: unknown, b: unknown) => a === b || JSON.stringify(a) === JSON.stringify(b);

/** Their list, with what I changed (field by field), added, removed and
 * reordered. Where both did, `choose` says whose; mine without a choice. */
function mergeList<T extends { id: string }>(
  base: T[],
  mine: T[],
  theirs: T[],
  choose: (id: string) => Choice | undefined,
): T[] {
  if (mine === base) return theirs;
  const was = new Map(base.map((x) => [x.id, x]));
  const now = new Map(mine.map((x) => [x.id, x]));
  const out = theirs.flatMap((x): T[] => {
    const old = was.get(x.id);
    if (!old) return [x];
    const m = now.get(x.id);
    if (!m) return choose(x.id) === "theirs" ? [x] : [];
    const own = changedFields(old, m);
    if (!own.length) return [x];
    const kept = choose(x.id) === "theirs" ? new Set(clashingFields(old, m, x)) : undefined;
    const merged = { ...x } as T & Entry & { hardware?: unknown; source?: unknown };
    for (const key of own) {
      if (kept?.has(key)) continue;
      (merged as Entry)[key] = (m as unknown as Entry)[key];
      if (key === "hardware_id") merged.hardware = (m as { hardware?: unknown }).hardware;
      if (key === "source_id") merged.source = (m as { source?: unknown }).source;
    }
    return [merged];
  });
  const listed = new Set(out.map((x) => x.id));
  for (const x of mine) {
    const old = was.get(x.id);
    // Mine new, or one they deleted that I changed and keep.
    if (!listed.has(x.id) && (!old || (choose(x.id) === "mine" && changedFields(old, x).length))) out.push(x);
  }
  const common = mine.map((x) => x.id).filter((id) => was.has(id));
  if (inOrder(common, ranks(base.map((x) => x.id))).size < common.length) {
    const rank = ranks(mine.map((x) => x.id));
    out.sort((a, b) => (rank.get(a.id) ?? Infinity) - (rank.get(b.id) ?? Infinity));
  }
  return out;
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
    const merged = mergeList<{ id: string }>(base[key], draft[key], next[key], (id) => choices[conflictId(key, id)]);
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

  // The entries the kept steps use come back, unless left deleted by choice.
  for (const [key, used] of [
    ["parts", Object.values(steps).flatMap((s) => s.parts.map((u) => u.part))],
    ["items", Object.values(steps).flatMap((s) => s.hardware.map((u) => u.item))],
  ] as const) {
    const has = new Set(out[key].map((x) => x.id));
    const wanted = new Set(used.filter((id) => !has.has(id) && choices[conflictId(key, id)] !== "theirs"));
    const back = (draft[key] as { id: string }[]).filter((x) => wanted.has(x.id));
    if (back.length) Object.assign(out, { [key]: [...out[key], ...back] });
  }

  const sectionChoice = (id: string) => choices[conflictId("sections", id)];
  const oldTitles = new Map(base.sections.map((s) => [s.id, s.title]));
  const mine = new Map(draft.sections.map((s) => [s.id, s]));
  const removed = (id: string) => oldTitles.has(id) && !mine.has(id);
  const old = new Set(base.sections.flatMap((s) => s.steps));
  let sections = next.sections
    .map((s) => ({
      ...s,
      steps: s.steps.filter(
        (id) =>
          !(deleted.has(id) && choices[id] !== "theirs") &&
          // Their new steps go with a section deleted by choice.
          !(removed(s.id) && sectionChoice(s.id) === "mine" && !old.has(id)),
      ),
    }))
    // A section I removed stays while it holds their steps.
    .filter((s) => !(removed(s.id) && !s.steps.length && sectionChoice(s.id) !== "theirs"))
    .map((s) => {
      const title = mine.get(s.id)?.title;
      const mineWins = sectionChoice(s.id) !== "theirs";
      return mineWins && title !== undefined && title !== oldTitles.get(s.id) ? { ...s, title } : s;
    });
  const mineOrder = draft.sections.map((s) => s.id);
  const known = mineOrder.filter((id) => oldTitles.has(id));
  if (inOrder(known, ranks(base.sections.map((s) => s.id))).size < known.length) {
    const rank = ranks(mineOrder);
    sections.sort((a, b) => (rank.get(a.id) ?? Infinity) - (rank.get(b.id) ?? Infinity));
  }
  mineOrder.forEach((id, i) => {
    const section = mine.get(id)!;
    const needed =
      !oldTitles.has(id) ||
      section.steps.some((step) => place.has(step)) ||
      // They deleted it, and my title for it is kept.
      (sectionChoice(id) === "mine" && section.title !== oldTitles.get(id));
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
  if (draft.removedPlaces) out.removedPlaces = draft.removedPlaces;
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
export function carryOver(
  draft: Draft,
  from: Base,
  to: Base,
  choices: Record<string, Choice> = {},
  changed?: ReadonlySet<string>,
): Draft {
  if (draft === from.draft) return to.draft;
  const was = summaries(from.outline);
  const now = summaries(to.outline);
  const { deleted } = stepChanges(from.draft.sections, draft.sections);
  const steps = { ...draft.steps };
  const picked = { ...choices };
  for (const [id, step] of was) {
    const theirs = changed ? !now.has(id) || changed.has(id) : now.get(id)?.version !== step.version;
    if (choices[id] === "mine" || !theirs) continue;
    delete steps[id];
    if (deleted.has(id)) picked[id] = "theirs";
  }
  const carried = rebase(from.outline, { ...draft, steps }, to.outline, picked, from.draft, to.draft);
  return carried.draft === carried.base ? to.draft : carried.draft;
}

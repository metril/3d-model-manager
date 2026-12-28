/**
 * The editor's draft of a guide: pure edits and undo history, laid over the
 * guide's outline. Lists and the order of steps are held whole (they are in the
 * outline); a step's content is held only once it has been changed.
 */
import { withMaker } from "@/lib/hardware";
import { placedCounts as placedInStep } from "./places";
import type {
  GuideAction,
  GuideIn,
  GuideItem,
  GuideNote,
  GuideOutline,
  GuidePart,
  GuideStep,
  GuideStepSummary,
  GuideTool,
  HardwareOut,
} from "@/api/types";
import { randomId } from "@/lib/randomId";

export type DraftItem = GuideItem & { hardware?: HardwareOut | null };
export interface DraftSection {
  id: string;
  title: string;
  /** Step ids, in order. */
  steps: string[];
}
export interface Draft {
  notes: GuideNote[];
  parts: GuidePart[];
  items: DraftItem[];
  tools: GuideTool[];
  sections: DraftSection[];
  /** Changed and new steps, whole. */
  steps: Record<string, GuideStep>;
  /** Ids the saved guide already uses, also in steps never opened. */
  /** Places taken out: moves of them go when saving. */
  removedPlaces?: string[];
  reserved: ReadonlySet<string>;
  /** Accept referenced files that changed, at the next save. */
  accept_changed?: boolean;
}
export type ListKey = "notes" | "parts" | "items" | "tools";

export const EMPTY_DRAFT: Draft = { notes: [], parts: [], items: [], tools: [], sections: [], steps: {}, reserved: new Set() };

export function fromOutline(outline: GuideOutline | null | undefined): Draft {
  if (!outline) return EMPTY_DRAFT;
  const steps = outline.sections.flatMap((s) => s.steps);
  return {
    notes: outline.notes,
    parts: outline.parts.map(({ status: _status, file_id: _file, ...part }) => part),
    // A name read back from the catalogue is not a custom one.
    items: outline.items.map((item) => ({
      ...item,
      name: item.hardware && item.name === item.hardware.name ? null : item.name,
    })),
    tools: outline.tools,
    sections: outline.sections.map((s) => ({ id: s.id, title: s.title, steps: s.steps.map((x) => x.id) })),
    steps: {},
    reserved: new Set([...outline.sections.map((s) => s.id), ...steps.flatMap((s) => [s.id, ...s.actions])]),
  };
}

export type ItemsIn = GuideIn["items"];
export const itemsIn = (items: DraftItem[]): ItemsIn => items.map(({ hardware: _hardware, source: _source, ...item }) => item);

/** The ids of places of items the draft no longer has, and of those removed. */
export function gonePlaces(draft: Draft, steps: Iterable<GuideStep>): Set<string> {
  const items = new Set(draft.items.map((i) => i.id));
  const gone = new Set(draft.removedPlaces);
  for (const step of steps)
    for (const a of step.actions) for (const p of a.places ?? []) if (!items.has(p.item)) gone.add(p.id);
  return gone;
}

/** A step's content, without what a removed entry left behind. `gone`: places
 * of other steps that are no more. */
export function liveStep(
  draft: Draft,
  step: GuideStep & { section?: string; version?: number },
  gone: ReadonlySet<string> = gonePlaces(draft, [step]),
): GuideStep {
  const { section: _section, version: _version, ...content } = step;
  const parts = new Set(draft.parts.map((p) => p.id));
  const items = new Set(draft.items.map((i) => i.id));
  const left = (a: GuideStep["actions"][number]) =>
    a.places?.some((p) => !items.has(p.item)) || a.moves.some((m) => gone.has(m.component));
  return {
    ...content,
    actions: content.actions.some(left)
      ? content.actions.map((a) =>
          left(a)
            ? {
                ...a,
                ...(a.places && { places: a.places.filter((p) => items.has(p.item)) }),
                moves: a.moves.filter((m) => !gone.has(m.component)),
              }
            : a,
        )
      : content.actions,
    parts: content.parts.filter((u) => parts.has(u.part)),
    hardware: content.hardware.filter((u) => items.has(u.item)),
  };
}

/** A step as the server takes it. */
export function stepIn(draft: Draft, step: GuideStep, gone?: ReadonlySet<string>): GuideStep {
  const live = liveStep(draft, step, gone);
  return { ...live, warnings: live.warnings.filter((w) => w.trim()) };
}

export function summaryOf(step: GuideStep): GuideStepSummary {
  const components: GuideStepSummary["components"] = {};
  for (const action of step.actions) {
    for (const { component, placements } of [...action.adds, ...action.moves]) {
      const old = components[component];
      // `null` is all of them.
      components[component] =
        !placements || old === null ? null : [...new Set([...(old ?? []), ...placements])].sort((a, b) => a - b);
    }
  }
  return {
    id: step.id,
    title: step.title,
    version: 0,
    minutes: step.minutes,
    difficulty: step.difficulty,
    action_count: step.actions.length,
    actions: step.actions.map((a) => a.id),
    parts: step.parts,
    hardware: step.hardware.map(({ item, quantity }) => ({ item, quantity })),
    photos: step.photos.map((p) => p.path),
    components,
    placed: placedInStep(step),
  };
}

export interface ViewSection extends Omit<DraftSection, "steps"> {
  steps: GuideStepSummary[];
}
export interface View {
  sections: ViewSection[];
  /** All steps, in order. */
  steps: GuideStepSummary[];
  byId: ReadonlyMap<string, GuideStepSummary>;
}

export function summaries(outline: Pick<GuideOutline, "sections"> | null | undefined): Map<string, GuideStepSummary> {
  return new Map(outline?.sections.flatMap((s) => s.steps.map((x) => [x.id, x] as const)));
}

// The same object for an unchanged step, so its rows are left alone.
const summed = new WeakMap<GuideStep, GuideStepSummary>();
function cachedSummary(step: GuideStep): GuideStepSummary {
  let summary = summed.get(step);
  if (!summary) summed.set(step, (summary = summaryOf(step)));
  return summary;
}

/** What every step amounts to now: the outline's summaries and the changed ones. */
export function viewOf(draft: Draft, base: ReadonlyMap<string, GuideStepSummary>): View {
  const parts = new Set(draft.parts.map((p) => p.id));
  const items = new Set(draft.items.map((i) => i.id));
  const byId = new Map<string, GuideStepSummary>();
  const sections = draft.sections.map((section) => ({
    ...section,
    steps: section.steps.flatMap((id) => {
      const edited = draft.steps[id];
      let summary = edited ? cachedSummary(edited) : base.get(id);
      if (!summary) return [];
      if (
        summary.parts.some((u) => !parts.has(u.part)) ||
        summary.hardware.some((u) => !items.has(u.item)) ||
        summary.placed?.some((u) => !items.has(u.item))
      ) {
        summary = {
          ...summary,
          parts: summary.parts.filter((u) => parts.has(u.part)),
          hardware: summary.hardware.filter((u) => items.has(u.item)),
          placed: summary.placed?.filter((u) => items.has(u.item)),
        };
      }
      byId.set(id, summary);
      return [summary];
    }),
  }));
  return { sections, steps: sections.flatMap((s) => s.steps), byId };
}

export const itemName = (item: DraftItem): string => item.name || item.hardware?.name || item.id;
/** With the maker, where only one will do. */
export const itemLabel = (item: DraftItem): string => withMaker(itemName(item), item.source);

/** Every id in use, of any kind. */
function usedIds(draft: Draft): Set<string> {
  const out = new Set(draft.reserved);
  for (const x of [...draft.notes, ...draft.parts, ...draft.items, ...draft.tools, ...draft.sections]) out.add(x.id);
  for (const id of draft.sections.flatMap((s) => s.steps)) out.add(id);
  for (const step of Object.values(draft.steps))
    for (const a of step.actions) {
      out.add(a.id);
      for (const p of a.places ?? []) out.add(p.id);
    }
  return out;
}

/** A fresh `ItemId`. Random, so that a deleted one's ticks never pass to a new item. */
export function newId(draft: Draft, prefix: string, taken = usedIds(draft)): string {
  for (;;) {
    const id = `${prefix}-${randomId().replace(/-/g, "").slice(0, 8)}`;
    if (!taken.has(id)) return id;
  }
}

/** A copy of the list with the entry at `from` moved to `to`. */
export function moved<T>(list: T[], from: number, to: number): T[] {
  if (from < 0 || from >= list.length) return list;
  const out = [...list];
  const [entry] = out.splice(from, 1);
  out.splice(Math.min(out.length, Math.max(0, to)), 0, entry);
  return out;
}

const patched = <T extends { id: string }>(list: T[], id: string, patch: Partial<T>): T[] =>
  list.map((x) => (x.id === id ? { ...x, ...patch } : x));

export function addSection(draft: Draft, id: string, title: string): Draft {
  return { ...draft, sections: [...draft.sections, { id, title, steps: [] }] };
}

export function updateSection(draft: Draft, id: string, patch: { title: string }): Draft {
  return { ...draft, sections: patched(draft.sections, id, patch) };
}

const forget = (steps: Draft["steps"], ids: string[]): Draft["steps"] =>
  ids.some((id) => id in steps)
    ? Object.fromEntries(Object.entries(steps).filter(([id]) => !ids.includes(id)))
    : steps;

export function removeSection(draft: Draft, id: string): Draft {
  const gone = draft.sections.find((s) => s.id === id)?.steps ?? [];
  return { ...draft, sections: draft.sections.filter((s) => s.id !== id), steps: forget(draft.steps, gone) };
}

export function moveSection(draft: Draft, id: string, by: number): Draft {
  const from = draft.sections.findIndex((s) => s.id === id);
  return { ...draft, sections: moved(draft.sections, from, from + by) };
}

export const emptyStep = (id: string, title: string): GuideStep => ({
  id,
  title,
  warnings: [],
  photos: [],
  hardware: [],
  parts: [],
  actions: [],
});

const has = (draft: Draft, id: string) => draft.sections.some((s) => s.steps.includes(id));

function mapOrder(draft: Draft, fn: (ids: string[], section: DraftSection) => string[]): Draft {
  return { ...draft, sections: draft.sections.map((s) => ({ ...s, steps: fn(s.steps, s) })) };
}

export function addStep(draft: Draft, sectionId: string, step: GuideStep): Draft {
  const next = mapOrder(draft, (ids, s) => (s.id === sectionId ? [...ids, step.id] : ids));
  return { ...next, steps: { ...next.steps, [step.id]: step } };
}

/** `step` is its content as loaded; the draft's own wins. */
export function updateStep(draft: Draft, step: GuideStep, change: (step: GuideStep) => GuideStep): Draft {
  if (!has(draft, step.id)) return draft;
  const old = draft.steps[step.id] ?? step;
  const next = change(old);
  return next === old ? draft : { ...draft, steps: { ...draft.steps, [step.id]: next } };
}

export function removeStep(draft: Draft, id: string): Draft {
  if (!has(draft, id)) return draft;
  const next = mapOrder(draft, (ids, s) => (s.steps.includes(id) ? ids.filter((x) => x !== id) : ids));
  return { ...next, steps: forget(next.steps, [id]) };
}

/** To `index` of a section (its own or another); past the end appends. */
export function moveStep(draft: Draft, id: string, sectionId: string, index: number): Draft {
  if (!has(draft, id) || !draft.sections.some((s) => s.id === sectionId)) return draft;
  return mapOrder(draft, (ids, s) => {
    const rest = ids.includes(id) ? ids.filter((x) => x !== id) : ids;
    if (s.id !== sectionId) return rest;
    return [...rest.slice(0, index), id, ...rest.slice(index)];
  });
}

export function duplicateStep(draft: Draft, step: GuideStep, newStepId: string): Draft {
  if (!has(draft, step.id)) return draft;
  const source = draft.steps[step.id] ?? step;
  const taken = usedIds(draft).add(newStepId);
  // The copy's places are new ones, and its moves follow them.
  const renamed = new Map<string, string>();
  const fresh = (prefix: string) => {
    const id = newId(draft, prefix, taken);
    taken.add(id);
    return id;
  };
  for (const a of source.actions) for (const p of a.places ?? []) renamed.set(p.id, fresh("place"));
  const actions = source.actions.map((a) => ({
    ...a,
    id: fresh("action"),
    places: a.places?.map((p) => ({ ...p, id: renamed.get(p.id)! })),
    moves: a.moves.map((m) => ({ ...m, component: renamed.get(m.component) ?? m.component })),
  }));
  const next = mapOrder(draft, (ids) => {
    const at = ids.indexOf(step.id);
    return at < 0 ? ids : [...ids.slice(0, at + 1), newStepId, ...ids.slice(at + 1)];
  });
  return { ...next, steps: { ...next.steps, [newStepId]: { ...source, id: newStepId, actions } } };
}

export const emptyAction = (id: string): GuideAction => ({ id, text: "", adds: [], moves: [] });

export function updateAction(draft: Draft, step: GuideStep, id: string, change: (action: GuideAction) => GuideAction): Draft {
  return updateStep(draft, step, (s) => ({ ...s, actions: s.actions.map((a) => (a.id === id ? change(a) : a)) }));
}

export function removeAction(draft: Draft, step: GuideStep, id: string): Draft {
  return updateStep(draft, step, (s) => ({ ...s, actions: s.actions.filter((a) => a.id !== id) }));
}

export function moveAction(draft: Draft, step: GuideStep, id: string, to: number): Draft {
  return updateStep(draft, step, (s) => ({ ...s, actions: moved(s.actions, s.actions.findIndex((a) => a.id === id), to) }));
}

/** Adds the entry, or replaces the one with its id. */
export function upsert<K extends ListKey>(draft: Draft, key: K, entry: Draft[K][number]): Draft {
  const list = draft[key] as { id: string }[];
  const next = list.some((x) => x.id === entry.id) ? list.map((x) => (x.id === entry.id ? entry : x)) : [...list, entry];
  return { ...draft, [key]: next };
}

/** Removes the entry, and its use by the changed steps; the others are
 * rewritten when saving. */
export function removeEntry(draft: Draft, key: ListKey, id: string): Draft {
  const out = { ...draft, [key]: (draft[key] as { id: string }[]).filter((x) => x.id !== id) } as Draft;
  if (key !== "parts" && key !== "items") return out;
  if (key === "parts") {
    const steps = Object.entries(out.steps).map(([stepId, s]) => [stepId, { ...s, parts: s.parts.filter((u) => u.part !== id) }]);
    return { ...out, steps: Object.fromEntries(steps) };
  }
  const places = Object.values(out.steps).flatMap((s) =>
    s.actions.flatMap((a) => (a.places ?? []).flatMap((p) => (p.item === id ? [p.id] : []))),
  );
  const steps = Object.entries(out.steps).map(([stepId, s]) => [stepId, { ...s, hardware: s.hardware.filter((u) => u.item !== id) }]);
  return withoutPlaces({ ...out, steps: Object.fromEntries(steps) }, places);
}

/** The draft's steps without these places and what moves them; the others
 * follow when saving. */
export function withoutPlaces(draft: Draft, ids: string[]): Draft {
  if (!ids.length) return draft;
  const gone = new Set(ids);
  const steps = Object.entries(draft.steps).map(([stepId, s]) => [
    stepId,
    {
      ...s,
      actions: s.actions.map((a) =>
        a.places?.some((p) => gone.has(p.id)) || a.moves.some((m) => gone.has(m.component))
          ? {
              ...a,
              ...(a.places && { places: a.places.filter((p) => !gone.has(p.id)) }),
              moves: a.moves.filter((m) => !gone.has(m.component)),
            }
          : a,
      ),
    },
  ]);
  return { ...draft, steps: Object.fromEntries(steps), removedPlaces: [...(draft.removedPlaces ?? []), ...ids] };
}

export interface FillComponent {
  name: string;
  ref: { path: string; part: string | null };
  placements?: unknown[];
}

export const refKey = (ref: { path: string; part?: string | null }) => `${ref.path}\0${ref.part ?? ""}`;

/** How many copies the assembly places, by ref. */
export function placedCounts(components: FillComponent[]): Map<string, { component: FillComponent; count: number }> {
  const out = new Map<string, { component: FillComponent; count: number }>();
  for (const component of components) {
    const key = refKey(component.ref);
    const count = component.placements?.length || 1;
    const old = out.get(key);
    if (old) old.count += count;
    else out.set(key, { component, count });
  }
  return out;
}

/** Adds the placed parts the list lacks. Listed quantities are left alone. */
export function fillFromAssembly(draft: Draft, components: FillComponent[]): { draft: Draft; added: number } {
  const listed = new Set(draft.parts.map((p) => refKey(p.ref)));
  const taken = usedIds(draft);
  const added: GuidePart[] = [];
  for (const [key, { component, count }] of placedCounts(components)) {
    if (listed.has(key)) continue;
    const id = newId(draft, "part", taken);
    taken.add(id);
    added.push({ id, name: component.name, ref: component.ref, quantity: Math.min(10000, count) });
  }
  return { draft: added.length ? { ...draft, parts: [...draft.parts, ...added] } : draft, added: added.length };
}


// -- history ---------------------------------------------------------------

const LIMIT = 200;

function sameDraft(a: Draft, b: Draft): boolean {
  const same = (x: unknown, y: unknown) => x === y || JSON.stringify(x) === JSON.stringify(y);
  return (
    a === b ||
    (a.accept_changed === b.accept_changed &&
      (["notes", "parts", "items", "tools", "sections", "steps"] as const).every((k) => same(a[k], b[k])))
  );
}

export interface History {
  past: Draft[];
  present: Draft;
  future: Draft[];
  /** Edits with the same key, one after another, are one step. */
  merge: string | null;
}

export type HistoryAction =
  | { type: "edit"; change: (draft: Draft) => Draft; merge?: string }
  | { type: "commit" }
  | { type: "undo" }
  | { type: "redo" }
  /** The saved guide changed under the history: every draft is told again. */
  | { type: "carry"; map: (draft: Draft) => Draft };

export const newHistory = (draft: Draft): History => ({ past: [], present: draft, future: [], merge: null });

export function historyReducer(state: History, action: HistoryAction): History {
  switch (action.type) {
    case "edit": {
      const next = action.change(state.present);
      if (next === state.present) return state;
      const merge = action.merge ?? null;
      const joins = merge !== null && merge === state.merge;
      const past = joins ? state.past : [...state.past.slice(1 - LIMIT), state.present];
      return { past, present: next, future: [], merge };
    }
    case "commit":
      return state.merge === null ? state : { ...state, merge: null };
    case "undo": {
      const previous = state.past.at(-1);
      if (!previous) return state;
      return { past: state.past.slice(0, -1), present: previous, future: [state.present, ...state.future], merge: null };
    }
    case "redo": {
      const [next, ...future] = state.future;
      if (!next) return state;
      return { past: [...state.past, state.present], present: next, future, merge: null };
    }
    case "carry": {
      const present = action.map(state.present);
      // Drafts that now say the same would be undo steps that do nothing.
      const distinct = (drafts: Draft[], after: Draft) =>
        drafts.map(action.map).filter((d, i, all) => !sameDraft(d, i ? all[i - 1] : after));
      return {
        past: distinct([...state.past].reverse(), present).reverse(),
        present,
        future: distinct(state.future, present),
        merge: null,
      };
    }
  }
}

export function addAction(draft: Draft, step: GuideStep, action: GuideAction): Draft {
  return updateStep(draft, step, (s) => ({ ...s, actions: [...s.actions, action] }));
}

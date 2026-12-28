/**
 * The editor's draft of a guide: pure edits and undo history. The draft is a
 * `GuideIn` whose bought items also carry their catalogue entry, for display.
 */
import type {
  GuideAction,
  GuideIn,
  GuideItem,
  GuideOut,
  GuidePart,
  GuideSection,
  GuideStep,
  HardwareOut,
} from "@/api/types";
import { randomId } from "@/lib/randomId";

export type DraftItem = GuideItem & { hardware?: HardwareOut | null };
export interface Draft extends Omit<GuideIn, "items"> {
  items: DraftItem[];
  /** Accept referenced files that changed, at the next save. */
  accept_changed?: boolean;
}

export const EMPTY_DRAFT: Draft = { notes: [], parts: [], items: [], tools: [], sections: [] };

export function fromGuide(guide: GuideOut | null | undefined): Draft {
  if (!guide) return EMPTY_DRAFT;
  return {
    notes: guide.notes,
    parts: guide.parts.map(({ status: _status, file_id: _file, ...part }) => part),
    // A name read back from the catalogue is not a custom one.
    items: guide.items.map((item) => ({
      ...item,
      name: item.hardware && item.name === item.hardware.name ? null : item.name,
    })),
    tools: guide.tools,
    sections: guide.sections,
  };
}

export function toGuideIn(draft: Draft): GuideIn & { accept_changed?: boolean } {
  return {
    ...draft,
    items: draft.items.map(({ hardware: _hardware, ...item }) => item),
    sections: draft.sections.map((section) => ({
      ...section,
      steps: section.steps.map((step) =>
        step.warnings.every((w) => w.trim()) ? step : { ...step, warnings: step.warnings.filter((w) => w.trim()) },
      ),
    })),
  };
}

export const itemName = (item: DraftItem): string => item.name || item.hardware?.name || item.id;

/** What the 3D playback and the shared guide components read. */
export function toPreview(draft: Draft, saved: GuideOut | null | undefined, revisionId: number): GuideOut {
  return {
    version: saved?.version ?? 0,
    revision_id: revisionId,
    notes: draft.notes,
    parts: draft.parts.map((part) => {
      const old = saved?.parts.find((p) => p.id === part.id);
      return { ...part, status: old?.status ?? "ok", file_id: old?.file_id ?? null };
    }),
    items: draft.items.map((item) => ({ ...item, name: itemName(item), hardware: item.hardware ?? null })),
    tools: draft.tools,
    sections: draft.sections,
    warnings: [],
    can_edit: true,
  };
}

export const stepsOf = (draft: Draft): GuideStep[] => draft.sections.flatMap((s) => s.steps);

/** Every id in use, of any kind. */
function usedIds(draft: Draft): Set<string> {
  const steps = stepsOf(draft);
  return new Set(
    [
      ...draft.notes,
      ...draft.parts,
      ...draft.items,
      ...draft.tools,
      ...draft.sections,
      ...steps,
      ...steps.flatMap((s) => s.actions),
    ].map((x) => x.id),
  );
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

export function updateSection(draft: Draft, id: string, patch: Partial<GuideSection>): Draft {
  return { ...draft, sections: patched(draft.sections, id, patch) };
}

export function removeSection(draft: Draft, id: string): Draft {
  return { ...draft, sections: draft.sections.filter((s) => s.id !== id) };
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

function mapSteps(draft: Draft, fn: (steps: GuideStep[], section: GuideSection) => GuideStep[]): Draft {
  return { ...draft, sections: draft.sections.map((s) => ({ ...s, steps: fn(s.steps, s) })) };
}

export function addStep(draft: Draft, sectionId: string, step: GuideStep): Draft {
  return mapSteps(draft, (steps, s) => (s.id === sectionId ? [...steps, step] : steps));
}

export function updateStep(draft: Draft, id: string, change: (step: GuideStep) => GuideStep): Draft {
  return mapSteps(draft, (steps) => steps.map((s) => (s.id === id ? change(s) : s)));
}

export function removeStep(draft: Draft, id: string): Draft {
  return mapSteps(draft, (steps) => steps.filter((s) => s.id !== id));
}

/** To `index` of a section (its own or another); past the end appends. */
export function moveStep(draft: Draft, id: string, sectionId: string, index: number): Draft {
  const step = stepsOf(draft).find((s) => s.id === id);
  if (!step || !draft.sections.some((s) => s.id === sectionId)) return draft;
  return mapSteps(removeStep(draft, id), (steps, s) =>
    s.id === sectionId ? [...steps.slice(0, index), step, ...steps.slice(index)] : steps,
  );
}

export function duplicateStep(draft: Draft, id: string, newStepId: string): Draft {
  const taken = usedIds(draft).add(newStepId);
  return mapSteps(draft, (steps) => {
    const at = steps.findIndex((s) => s.id === id);
    if (at < 0) return steps;
    const actions = steps[at].actions.map((a) => {
      const actionId = newId(draft, "action", taken);
      taken.add(actionId);
      return { ...a, id: actionId };
    });
    return [...steps.slice(0, at + 1), { ...steps[at], id: newStepId, actions }, ...steps.slice(at + 1)];
  });
}

export const emptyAction = (id: string): GuideAction => ({ id, text: "", adds: [], moves: [] });

export function updateAction(draft: Draft, id: string, change: (action: GuideAction) => GuideAction): Draft {
  return mapSteps(draft, (steps) =>
    steps.map((step) =>
      step.actions.some((a) => a.id === id)
        ? { ...step, actions: step.actions.map((a) => (a.id === id ? change(a) : a)) }
        : step,
    ),
  );
}

export function removeAction(draft: Draft, id: string): Draft {
  return mapSteps(draft, (steps) => steps.map((s) => ({ ...s, actions: s.actions.filter((a) => a.id !== id) })));
}

export function moveAction(draft: Draft, stepId: string, id: string, to: number): Draft {
  return updateStep(draft, stepId, (step) => ({
    ...step,
    actions: moved(step.actions, step.actions.findIndex((a) => a.id === id), to),
  }));
}

/** Adds the entry, or replaces the one with its id. */
export function upsert<K extends "notes" | "parts" | "items" | "tools">(draft: Draft, key: K, entry: Draft[K][number]): Draft {
  const list = draft[key] as { id: string }[];
  const next = list.some((x) => x.id === entry.id) ? list.map((x) => (x.id === entry.id ? entry : x)) : [...list, entry];
  return { ...draft, [key]: next };
}

/** Removes the entry and every step's use of it. */
export function removeEntry(draft: Draft, key: "notes" | "parts" | "items" | "tools", id: string): Draft {
  const out = { ...draft, [key]: (draft[key] as { id: string }[]).filter((x) => x.id !== id) } as Draft;
  if (key === "parts") return mapSteps(out, (steps) => steps.map((s) => ({ ...s, parts: s.parts.filter((u) => u.part !== id) })));
  if (key === "items")
    return mapSteps(out, (steps) => steps.map((s) => ({ ...s, hardware: s.hardware.filter((u) => u.item !== id) })));
  return out;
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
  | { type: "reset"; draft: Draft };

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
    case "reset":
      return newHistory(action.draft);
  }
}

export function addAction(draft: Draft, stepId: string, action: GuideAction): Draft {
  return updateStep(draft, stepId, (step) => ({ ...step, actions: [...step.actions, action] }));
}

/** Pure edits of an action's places (bought parts in 3D), and which holes they
 * can go into. */
import type { AssemblyHole, GuideAction, GuidePlace, GuideStep, GuideVector } from "@/api/types";
import { newId, updateAction, type Draft } from "./draft";

export interface Seat {
  at: GuideVector;
  axis: GuideVector;
}

/** The server's limit of one place; further pieces start the next. */
const PER_PLACE = 2000;

const tidy = (n: number) => Math.round(n * 1000) / 1000 + 0;
const dot = (a: GuideVector, b: GuideVector) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const sameAxis = (a: GuideVector, b: GuideVector) => dot(a, b) > 0.9999;

/** `point` moved `by` mm along the axis. */
export const along = (point: GuideVector, axis: GuideVector, by: number) =>
  point.map((v, i) => tidy(v + axis[i] * by)) as GuideVector;

/** Where a piece sits for a hole: at its mouth, or `other`: the far end of a
 * through hole; `depth` mm into it. */
export function holeSeat(hole: AssemblyHole, other: boolean, depth: number): Seat {
  const flip = other && hole.through;
  const axis = flip ? (hole.axis.map((v) => -v + 0) as GuideVector) : hole.axis;
  const mouth = flip ? along(hole.at, hole.axis, -hole.depth) : hole.at;
  return { axis, at: along(mouth, axis, -depth) };
}

/** Another piece is already on this line into the part, within the hole. */
export function occupied(places: GuidePlace[], seat: Seat): boolean {
  return places.some(
    (place) =>
      sameAxis(place.axis, seat.axis) &&
      place.at.some((at) => Math.hypot(at[0] - seat.at[0], at[1] - seat.at[1], at[2] - seat.at[2]) < 0.5),
  );
}

/** Holes of the same size, facing the same way, in the same plane. */
export function likeHoles(holes: AssemblyHole[], like: AssemblyHole): AssemblyHole[] {
  return holes.filter(
    (h) =>
      Math.abs(h.d - like.d) <= 0.2 &&
      sameAxis(h.axis, like.axis) &&
      Math.abs(dot(h.at, like.axis) - dot(like.at, like.axis)) <= 0.5,
  );
}

/** Adds pieces to the action: those with a place's axis join it, another axis
 * starts the next place. */
export function addPieces(draft: Draft, step: GuideStep, actionId: string, item: string, seats: Seat[]): Draft {
  if (!seats.length) return draft;
  return updateAction(draft, step, actionId, (action) => {
    const places = [...(action.places ?? [])];
    for (const { at, axis } of seats) {
      const i = places.findIndex((p) => p.item === item && sameAxis(p.axis, axis) && p.at.length < PER_PLACE);
      if (i < 0) places.push({ id: newId(draft, "place"), item, at: [at], axis });
      else places[i] = { ...places[i], at: [...places[i].at, at] };
    }
    return { ...action, places };
  });
}

export function updatePlace(action: GuideAction, id: string, change: Partial<GuidePlace>): GuideAction {
  return { ...action, places: (action.places ?? []).map((p) => (p.id === id ? { ...p, ...change } : p)) };
}

/** Also what moves it. */
export function removePlace(draft: Draft, step: GuideStep, actionId: string, id: string): Draft {
  const gone = updateAction(draft, step, actionId, (a) => ({ ...a, places: (a.places ?? []).filter((p) => p.id !== id) }));
  const content = gone.steps[step.id];
  if (!content?.actions.some((a) => a.moves.some((m) => m.component === id))) return gone;
  const actions = content.actions.map((a) => ({ ...a, moves: a.moves.filter((m) => m.component !== id) }));
  return { ...gone, steps: { ...gone.steps, [step.id]: { ...content, actions } } };
}

/** Pieces of an item placed in the step. */
export function placedIn(step: Pick<GuideStep, "actions">, item: string): number {
  let n = 0;
  for (const action of step.actions) for (const p of action.places ?? []) if (p.item === item) n += p.at.length;
  return n;
}

/** Every bought part's pieces in the step, by item. */
export function placedCounts(step: Pick<GuideStep, "actions">): { item: string; count: number }[] {
  const out = new Map<string, number>();
  for (const action of step.actions)
    for (const p of action.places ?? []) out.set(p.item, (out.get(p.item) ?? 0) + p.at.length);
  return [...out].map(([item, count]) => ({ item, count }));
}

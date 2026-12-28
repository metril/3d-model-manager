/**
 * Pure maths of guide playback. Offsets are mm from the assembled place, in the
 * assembly frame (Z up). References to components or placements the assembly
 * doesn't have are ignored.
 *
 * Visibility: a placement shows from the first action that adds or moves it; one
 * no action names is there from the start, as "fitted". At an action, named
 * placements are "new", earlier ones "fitted", later ones "hidden".
 */
import type {
  GuideAction,
  GuideMotionAction,
  GuideOut,
  GuideOutline,
  GuideSection,
  GuideStep,
  GuideVector,
} from "@/api/types";
import { toYUp, unionBoxes, type Box, type Instance } from "@/components/viewer/assembly/assemblyMath";

export interface FlatAction {
  action: GuideAction;
  section: Pick<GuideSection, "id" | "title">;
  step: Pick<GuideStep, "id" | "title">;
  /** Its motion page isn't in yet. */
  pending?: boolean;
  /** Position in the whole guide. */
  index: number;
  /** Position in its step. */
  inStep: number;
}

export type GuidePhase = "new" | "fitted" | "hidden";

/** One placement during one action. */
export interface PlacementMotion {
  phase: GuidePhase;
  /** At least one point; a single one means it stays put. */
  path: GuideVector[];
}

export interface PlacementPose {
  visible: boolean;
  phase: GuidePhase;
  offset: GuideVector;
}

/** By component id, indexed by placement. */
export type ActionFrame = Map<string, PlacementMotion[]>;

export interface GuideComponent {
  id: string;
  placements?: unknown[];
}

const HOME: GuideVector[] = [[0, 0, 0]];

export function flattenGuide(guide: Pick<GuideOut, "sections"> | null | undefined): FlatAction[] {
  const out: FlatAction[] = [];
  for (const section of guide?.sections ?? []) {
    for (const step of section.steps) {
      step.actions.forEach((action, inStep) => out.push({ action, section, step, index: out.length, inStep }));
    }
  }
  return out;
}

/** An outline's actions in order, with the movements loaded so far. One whose
 * page isn't in names nothing, except that a step's first such action adds what
 * its step names, so those still hide until their turn. */
export function flattenOutline(
  outline: Pick<GuideOutline, "sections"> | null | undefined,
  motion: ReadonlyMap<string, GuideMotionAction>,
): FlatAction[] {
  const out: FlatAction[] = [];
  for (const section of outline?.sections ?? []) {
    for (const step of section.steps) {
      let named = false;
      step.actions.forEach((id, inStep) => {
        const loaded = motion.get(id);
        let adds = loaded?.adds ?? [];
        if (!loaded && !named) {
          named = true;
          adds = Object.entries(step.components).map(([component, placements]) => ({ component, placements }));
        }
        const places = loaded?.places ?? [];
        const action = { id, text: "", adds, moves: loaded?.moves ?? [], places, camera: loaded?.camera };
        out.push({ action, section, step, index: out.length, inStep, pending: !loaded });
      });
    }
  }
  return out;
}

/** When one placement appears and how it has moved, by action position. */
interface SlotIndex {
  /** The actions naming it, ascending. */
  named: number[];
  /** Those that move it, ascending. */
  moves: { at: number; path: GuideVector[] }[];
}

type GuideIndex = Map<string, (SlotIndex | undefined)[]>;

const indexes = new WeakMap<FlatAction[], { components: GuideComponent[]; index: GuideIndex }>();

/** Built once per guide and assembly, so showing an action replays nothing. */
function guideIndex(components: GuideComponent[], actions: FlatAction[]): GuideIndex {
  const cached = indexes.get(actions);
  if (cached?.components === components) return cached.index;
  const index: GuideIndex = new Map(
    components.map((c) => [c.id, new Array<SlotIndex | undefined>(c.placements?.length || 1).fill(undefined)]),
  );
  actions.forEach(({ action }, at) => {
    // A place is a component of its own, its pieces the placements.
    const places = (action.places ?? []).map((place) => {
      if (!index.has(place.id)) index.set(place.id, new Array<SlotIndex | undefined>(place.at.length).fill(undefined));
      return { component: place.id, placements: undefined, path: place.path ?? undefined };
    });
    // Moves last, so a move of the same placement decides its path.
    for (const ref of [...action.adds, ...places, ...action.moves]) {
      const slots = index.get(ref.component);
      if (!slots) continue;
      const path = "path" in ref ? (ref as { path: GuideVector[] }).path : undefined;
      for (const p of ref.placements ?? slots.keys()) {
        if (p < 0 || p >= slots.length) continue;
        const slot = (slots[p] ??= { named: [], moves: [] });
        if (slot.named.at(-1) !== at) slot.named.push(at);
        if (!path?.length) continue;
        if (slot.moves.at(-1)?.at === at) slot.moves.pop();
        slot.moves.push({ at, path });
      }
    }
  });
  indexes.set(actions, { components, index });
  return index;
}

/** How many of the ascending `list` come before `at`. */
function before<T>(list: T[], at: number, position: (item: T) => number): number {
  let low = 0;
  let high = list.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (position(list[middle]) < at) low = middle + 1;
    else high = middle;
  }
  return low;
}

export function actionFrame(components: GuideComponent[], actions: FlatAction[], index: number): ActionFrame {
  return new Map(
    [...guideIndex(components, actions)].map(([id, slots]) => [
      id,
      slots.map((slot): PlacementMotion => {
        // "fitted" when no action names the placement.
        if (!slot) return { phase: "fitted", path: HOME };
        if (slot.named[0] > index) return { phase: "hidden", path: HOME };
        const now = slot.named[before(slot.named, index, (n) => n)] === index;
        const moved = before(slot.moves, index, (m) => m.at);
        const move = slot.moves[moved];
        const last = slot.moves[moved - 1];
        const rest = last ? [last.path[last.path.length - 1]] : HOME;
        return now ? { phase: "new", path: move?.at === index ? move.path : rest } : { phase: "fitted", path: rest };
      }),
    ]),
  );
}

export function easeInOut(t: number): number {
  return t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2;
}

function segment(a: GuideVector, b: GuideVector): number {
  return Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]);
}

export function pathLength(path: GuideVector[]): number {
  let total = 0;
  for (let i = 1; i < path.length; i++) total += segment(path[i - 1], path[i]);
  return total;
}

/** The point at `progress` 0..1: constant speed along the whole path, eased
 * overall. Writes into `out` (called every frame). */
export function samplePath(path: GuideVector[], progress: number, out: GuideVector = [0, 0, 0]): GuideVector {
  const t = easeInOut(Math.min(1, Math.max(0, progress)));
  let left = t * pathLength(path);
  let at = path.length - 1;
  let k = 0;
  if (t < 1) {
    for (let i = 1; i < path.length; i++) {
      const length = segment(path[i - 1], path[i]);
      if (length > 0 && left <= length) {
        at = i;
        k = left / length - 1;
        break;
      }
      left -= length;
    }
  }
  const to = path[at];
  const from = path[at - 1] ?? to;
  for (let a = 0; a < 3; a++) out[a] = to[a] + (to[a] - from[a]) * k;
  return out;
}

export function guidePose(
  components: GuideComponent[],
  actions: FlatAction[],
  index: number,
  progress: number,
): Map<string, PlacementPose[]> {
  return new Map(
    [...actionFrame(components, actions, index)].map(([id, slots]) => [
      id,
      slots.map(({ phase, path }) => ({ visible: phase !== "hidden", phase, offset: samplePath(path, progress) })),
    ]),
  );
}

const MM_PER_SECOND = 60;

/** Seconds at speed 1, from the longest path of the action. */
export function actionDuration(frame: ActionFrame): number {
  let longest = 0;
  for (const slots of frame.values())
    for (const slot of slots) if (slot.phase === "new") longest = Math.max(longest, pathLength(slot.path));
  return Math.min(4, Math.max(0.8, longest / MM_PER_SECOND));
}

/** Boxes, in assembly coordinates, of everything shown during the action, at
 * every path point, so the whole motion is in frame. */
export function visibleBoxes(
  instances: Pick<Instance, "componentId" | "index" | "box">[],
  shift: GuideVector,
  frame: ActionFrame,
): Box[] {
  const boxes: Box[] = [];
  for (const { componentId, index, box } of instances) {
    const slot = frame.get(componentId)?.[index];
    if (!box || !slot || slot.phase === "hidden") continue;
    for (const offset of slot.path) {
      const o = toYUp(offset);
      const at = (p: GuideVector): GuideVector => [p[0] - shift[0] + o[0], p[1] - shift[1] + o[1], p[2] - shift[2] + o[2]];
      const lo = at(box.min);
      const hi = at(box.max);
      // Y-up back to Z-up: (x, y, z) -> (x, -z, y).
      boxes.push({ min: [lo[0], 0 - hi[2], lo[1]], max: [hi[0], 0 - lo[2], hi[1]] });
    }
  }
  return boxes;
}

export function visibleBounds(...of: Parameters<typeof visibleBoxes>): Box | null {
  return unionBoxes(visibleBoxes(...of));
}

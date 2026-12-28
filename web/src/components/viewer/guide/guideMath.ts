/**
 * Pure maths of guide playback. Offsets are mm from the assembled place, in the
 * assembly frame (Z up). References to components or placements the assembly
 * doesn't have are ignored.
 *
 * Visibility: a placement shows from the first action that adds or moves it.
 * A component no action names is there from the start. At an action, named
 * placements are "new", earlier ones "fitted", later ones "hidden".
 */
import type { GuideAction, GuideOut, GuideSection, GuideStep, GuideVector } from "@/api/types";
import { toYUp, unionBoxes, type Box, type Instance } from "@/components/viewer/assembly/assemblyMath";

export interface FlatAction {
  action: GuideAction;
  section: GuideSection;
  step: GuideStep;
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

export function actionFrame(components: GuideComponent[], actions: FlatAction[], index: number): ActionFrame {
  const counts = new Map(components.map((c) => [c.id, c.placements?.length || 1]));
  const frame: ActionFrame = new Map(
    components.map((c) => [c.id, Array.from({ length: counts.get(c.id)! }, () => ({ phase: "hidden", path: HOME }))]),
  );
  const named = new Set<string>();

  actions.forEach(({ action }, i) => {
    // Adds first, so a move of the same placement decides its path.
    for (const ref of [...action.adds, ...action.moves]) {
      const slots = frame.get(ref.component);
      if (!slots) continue;
      const path = "path" in ref ? (ref as { path: GuideVector[] }).path : undefined;
      for (const p of ref.placements ?? slots.keys()) {
        const slot = slots[p];
        if (!slot) continue;
        named.add(ref.component);
        if (i < index) {
          slot.phase = "fitted";
          if (path?.length) slot.path = [path[path.length - 1]];
        } else if (i === index) {
          slot.phase = "new";
          if (path?.length) slot.path = path;
        }
      }
    }
  });

  for (const [id, slots] of frame) {
    if (!named.has(id)) for (const slot of slots) slot.phase = "fitted";
  }
  return frame;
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

/** Box, in assembly coordinates, of everything shown during the action (all
 * path points, so the whole motion is in frame). */
export function visibleBounds(
  instances: Pick<Instance, "componentId" | "index" | "box">[],
  shift: GuideVector,
  frame: ActionFrame,
): Box | null {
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
  return unionBoxes(boxes);
}

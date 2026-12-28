/**
 * Pure (three.js-free, so the main bundle may import it) maths of the saved
 * assembly: what to draw, where it sits, and how a view moves it.
 *
 * Document coordinates are mm, Z-up. The scene is Y-up: (x, y, z) -> (x, z, -y).
 */
import type { Assembly, AssemblyComponent, AssemblyGroup, AssemblyView, Placement, Vec3 } from "@/api/assemblies";

export const PARTS_VERSION = 1;

const IDENTITY: Placement = { position: [0, 0, 0], rotation: [0, 0, 0, 1] };
const HOME: Vec3 = [0, 0, 0];

export interface Box {
  min: Vec3;
  max: Vec3;
}

/** One drawn copy of a component. */
export interface Instance {
  /** Negative, so it never meets a file view's part id. */
  id: number;
  componentId: string;
  /** Which of the component's placements. */
  index: number;
  url: string;
  node: string | null;
  placement: Placement;
  /** Assembled, in the centred and grounded Y-up scene. */
  box: Box | null;
}

export function toYUp([x, y, z]: Vec3): Vec3 {
  return [x, z, y === 0 ? 0 : -y];
}

/** `R p + t` with `R` from the quaternion `[x, y, z, w]`. */
export function applyPlacement(p: Vec3, { position, rotation }: Placement): Vec3 {
  const [qx, qy, qz, qw] = rotation;
  const [x, y, z] = p;
  const tx = 2 * (qy * z - qz * y);
  const ty = 2 * (qz * x - qx * z);
  const tz = 2 * (qx * y - qy * x);
  return [
    x + qw * tx + (qy * tz - qz * ty) + position[0],
    y + qw * ty + (qz * tx - qx * tz) + position[1],
    z + qw * tz + (qx * ty - qy * tx) + position[2],
  ];
}

function boxOf(points: Vec3[]): Box {
  const min: Vec3 = [Infinity, Infinity, Infinity];
  const max: Vec3 = [-Infinity, -Infinity, -Infinity];
  for (const p of points) {
    for (let a = 0; a < 3; a++) {
      min[a] = Math.min(min[a], p[a]);
      max[a] = Math.max(max[a], p[a]);
    }
  }
  return { min, max };
}

/** A file-coordinate box, placed, then turned Y-up. */
export function placedBox([lo, hi]: [Vec3, Vec3], placement: Placement): Box {
  const corners: Vec3[] = [];
  for (const x of [lo[0], hi[0]])
    for (const y of [lo[1], hi[1]])
      for (const z of [lo[2], hi[2]]) corners.push(toYUp(applyPlacement([x, y, z], placement)));
  return boxOf(corners);
}

export function unionBoxes(boxes: Box[]): Box | null {
  return boxes.length ? boxOf(boxes.flatMap((b) => [b.min, b.max])) : null;
}

export function isDrawable(c: AssemblyComponent): boolean {
  if (c.status === "missing" || c.status === "pending" || !c.blob_hash) return false;
  return c.ref.part === null || Boolean(c.node);
}

/** A box in a file's own frame (mm, Z-up). */
export type FileBox = [Vec3, Vec3];

/** Everything drawable, plus the assembled frame: `shift` centres it on X/Z and
 * stands it on the ground. Measured from the assembled state only, so no
 * explode value rescales the scene. */
export function buildInstances(
  components: AssemblyComponent[],
  wholeFileUrl: (component: AssemblyComponent) => string,
  /** Whole files carry no box in the document: theirs, by url, once loaded. */
  measured?: ReadonlyMap<string, FileBox>,
): { instances: Instance[]; box: Box | null; shift: Vec3 } {
  const instances: Instance[] = [];
  let id = 0;
  for (const c of components) {
    if (!isDrawable(c)) continue;
    const url = c.ref.part === null ? wholeFileUrl(c) : `/api/blobs/${c.blob_hash}/parts.glb?v=${PARTS_VERSION}`;
    const bbox = c.bbox ?? measured?.get(url);
    for (const [index, placement] of (c.placements?.length ? c.placements : [IDENTITY]).entries()) {
      instances.push({
        id: --id,
        componentId: c.id,
        index,
        url,
        node: c.ref.part === null ? null : c.node,
        placement,
        box: bbox ? placedBox(bbox, placement) : null,
      });
    }
  }
  const all = unionBoxes(instances.flatMap((i) => (i.box ? [i.box] : [])));
  if (!all) return { instances, box: null, shift: HOME };
  const shift: Vec3 = [-(all.min[0] + all.max[0]) / 2 || 0, -all.min[1] || 0, -(all.min[2] + all.max[2]) / 2 || 0];
  const move = (b: Box): Box => ({
    min: [b.min[0] + shift[0], b.min[1] + shift[1], b.min[2] + shift[2]],
    max: [b.max[0] + shift[0], b.max[1] + shift[1], b.max[2] + shift[2]],
  });
  return { instances: instances.map((i) => (i.box ? { ...i, box: move(i.box) } : i)), box: move(all), shift };
}

export function viewSteps(view: AssemblyView | undefined): number[] {
  const steps = (view?.moves ?? []).flatMap((m) => (m.step == null ? [] : [m.step]));
  return [...new Set(steps)].sort((a, b) => a - b);
}

/** Where a component is, in document coordinates. While stepping (`step` not
 * null): earlier steps are home, this step follows the slider, later steps are
 * hidden, and parts without a step stay home. */
export function componentPose(
  view: AssemblyView | undefined,
  componentId: string,
  explode: number,
  step: number | null,
): { offset: Vec3; hidden: boolean } {
  const move = view?.moves.find((m) => m.component === componentId);
  if (!move) return { offset: HOME, hidden: false };
  if (step !== null) {
    if (move.step == null || move.step < step) return { offset: HOME, hidden: false };
    if (move.step > step) return { offset: HOME, hidden: true };
  }
  const k = move.distance * explode;
  if (k === 0) return { offset: HOME, hidden: false };
  const [x, y, z] = move.direction;
  return { offset: [x * k, y * k, z * k], hidden: false };
}

/** Component ids at or under a group or component id. */
export function componentsUnder(
  id: string,
  kind: "group" | "component",
  groups: AssemblyGroup[],
  components: AssemblyComponent[],
): string[] {
  if (kind === "component") return [id];
  const inside = new Set([id]);
  // Groups are at most 8 deep, in any order.
  for (let grew = true; grew; ) {
    grew = false;
    for (const g of groups) {
      if (g.parent && inside.has(g.parent) && !inside.has(g.id)) {
        inside.add(g.id);
        grew = true;
      }
    }
  }
  return components.filter((c) => c.group && inside.has(c.group)).map((c) => c.id);
}

export function findView(doc: Assembly, id: string | undefined): AssemblyView | undefined {
  return doc.views.find((v) => v.id === id) ?? doc.views[0];
}

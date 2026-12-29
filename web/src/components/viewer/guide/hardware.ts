/**
 * Bought parts in guide playback, pure (three-free: the main bundle imports it).
 * Shapes come from the server; assembly coordinates, mm.
 */
import type { GuideItem, GuidePlace, GuideVector, HardwareCadPose, HardwareOut, HardwareShape } from "@/api/types";
import type { Box } from "@/components/viewer/assembly/assemblyMath";
import type { FlatAction, PlacementMotion } from "@/components/viewer/guide/guideMath";

/** How one bought item is drawn. */
export interface DrawnHardware {
  /** Items that look the same share it: one geometry, one draw call. */
  key: string;
  shape: HardwareShape | null;
  cad: { url: string; pose: HardwareCadPose; length: number | null } | null;
  /** Threaded: turns while driven in. */
  spins: boolean;
}

const THREADED: ReadonlySet<string> = new Set(["screw", "nut", "standoff", "threaded_rod"]);
/** Over a whole slide: few, so they can be followed. */
const TURNS = 3;

/** How far a threaded piece is turned about its axis at `offset` from its seat,
 * radians. Right hand: it turns the way it advances, back to 0 at rest. */
export function turnAt(path: GuideVector[], axis: GuideVector, offset: GuideVector): number {
  const along = (p: GuideVector) => p[0] * axis[0] + p[1] * axis[1] + p[2] * axis[2];
  const far = Math.max(...path.map((p) => Math.abs(along(p))));
  return far ? (TURNS * 2 * Math.PI * along(offset)) / far : 0;
}

export type ItemLike = Pick<GuideItem, "id" | "source_id" | "source"> & { hardware?: HardwareOut | null };

/** `null`: listed, not drawn (no shape yet and no file). */
export function drawnHardware(item: ItemLike): DrawnHardware | null {
  const hardware = item.hardware;
  if (!hardware) return null;
  // The named maker's own file, as the server's pictures pick it.
  const own = item.source_id != null ? item.source?.cad : null;
  const file = own && own.state !== "failed" ? own : hardware.cad;
  const cad = file?.state === "ready" && file.mesh_url && file.pose ? { url: file.mesh_url, pose: file.pose, length: file.length } : null;
  const shape = hardware.shape ?? null;
  if (!shape && !cad) return null;
  const spins = THREADED.has(hardware.category);
  return { key: JSON.stringify([cad ?? shape?.solids, spins]), shape, cad, spins };
}

export function drawnKit(items: ItemLike[] | undefined): Map<string, DrawnHardware> {
  const out = new Map<string, DrawnHardware>();
  for (const item of items ?? []) {
    const drawn = drawnHardware(item);
    if (drawn) out.set(item.id, drawn);
  }
  return out;
}

/** Radius and the two ends along the axis, from the seat. */
export function reach(drawn: DrawnHardware): { r: number; from: number; to: number } {
  if (!drawn.shape) return { r: 10, from: -10, to: 10 };
  let r = 0;
  let from = Infinity;
  let to = -Infinity;
  for (const solid of drawn.shape.solids) {
    if (solid.kind === "box") {
      r = Math.max(r, Math.hypot(solid.size[0], solid.size[1]) / 2);
      from = Math.min(from, solid.z - solid.size[2] / 2);
      to = Math.max(to, solid.z + solid.size[2] / 2);
    } else {
      for (const [radius, z] of solid.profile) {
        r = Math.max(r, radius);
        from = Math.min(from, z);
        to = Math.max(to, z);
      }
    }
  }
  return { r, from, to };
}

const SLIDE_MM = 15;

/** Without a path a piece slides in along its axis. */
export function slidePath(axis: GuideVector, drawn: DrawnHardware): GuideVector[] {
  const { from, to } = reach(drawn);
  // What is drawn, as the server's pictures measure it.
  const length = drawn.cad?.length ?? drawn.shape?.length ?? to - from;
  const far = Math.max(1.5 * length, SLIDE_MM);
  return [[axis[0] * far, axis[1] * far, axis[2] * far], [0, 0, 0]];
}

/** The actions with only the places that can be drawn, each with its path.
 * Actions without places are the same objects. */
export function withSlides(actions: FlatAction[], kit: ReadonlyMap<string, DrawnHardware>): FlatAction[] {
  if (!actions.some((a) => a.action.places?.length)) return actions;
  return actions.map((entry) => {
    const places = entry.action.places;
    if (!places?.length) return entry;
    const drawn = places.flatMap((place) => {
      const hardware = kit.get(place.item);
      return hardware ? { ...place, path: place.path ?? slidePath(place.axis, hardware) } : [];
    });
    return { ...entry, action: { ...entry.action, places: drawn } };
  });
}

/** One place on stage during an action. */
export interface StagePlace {
  place: GuidePlace;
  hardware: DrawnHardware;
  /** Per piece. */
  motions: PlacementMotion[];
}

export type Look = "new" | "fitted" | "selected";

/** Named pieces take the mark; those being fitted only while none is named. */
export const isMarked = (look: Look, naming: boolean) => look === "selected" || (look === "new" && !naming);

export interface Piece {
  place: GuidePlace;
  index: number;
  /** From the seat. Of a moving batch: none, its group carries the path. */
  offset: GuideVector;
}

/** One instanced draw call. */
export interface Batch {
  id: string;
  hardware: DrawnHardware;
  look: Look;
  /** Set while the batch moves in this action: one matrix per frame for all. */
  path: GuideVector[] | null;
  pieces: Piece[];
}

/** Pieces at rest go into one batch per shape and look; those moving into one
 * per place and path. */
export function batchPieces(places: StagePlace[], selected: ReadonlySet<string>): Batch[] {
  const batches = new Map<string, Batch>();
  for (const { place, hardware, motions } of places) {
    const paths: GuideVector[][] = [];
    motions.forEach(({ phase, path }, index) => {
      if (phase === "hidden" || index >= place.at.length) return;
      const look: Look = selected.has(place.id) ? "selected" : phase;
      const moving = path.length > 1;
      let id = `${look}|${hardware.key}`;
      if (moving) {
        let n = paths.indexOf(path);
        if (n < 0) n = paths.push(path) - 1;
        id += `|${place.id}|${n}`;
      }
      let batch = batches.get(id);
      if (!batch) batches.set(id, (batch = { id, hardware, look, path: moving ? path : null, pieces: [] }));
      batch.pieces.push({ place, index, offset: moving ? [0, 0, 0] : path[0] });
    });
  }
  return [...batches.values()];
}

/** Boxes of the pieces shown, at every path point. */
export function pieceBoxes(places: StagePlace[]): Box[] {
  const boxes: Box[] = [];
  for (const { place, hardware, motions } of places) {
    const { r, from, to } = reach(hardware);
    motions.forEach(({ phase, path }, index) => {
      const at = place.at[index];
      if (phase === "hidden" || !at) return;
      for (const offset of path) {
        const min: GuideVector = [0, 0, 0];
        const max: GuideVector = [0, 0, 0];
        for (let a = 0; a < 3; a++) {
          const centre = at[a] + offset[a];
          const ends = [centre + place.axis[a] * from, centre + place.axis[a] * to];
          // How far a disc of radius r across the axis reaches along this one.
          const side = r * Math.sqrt(Math.max(0, 1 - place.axis[a] ** 2));
          min[a] = Math.min(...ends) - side;
          max[a] = Math.max(...ends) + side;
        }
        boxes.push({ min, max });
      }
    });
  }
  return boxes;
}

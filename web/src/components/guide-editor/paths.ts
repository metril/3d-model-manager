/** "Direction and distance" as a view of a two-point path. Offsets are mm from
 * the assembled place, Z-up; the first point is where the part starts. */
import type { GuideVector } from "@/api/types";

/** Which way the part moves, and from which side it therefore starts. */
export const DIRECTIONS = {
  down: [0, 0, 1],
  up: [0, 0, -1],
  left: [1, 0, 0],
  right: [-1, 0, 0],
  back: [0, -1, 0],
  forward: [0, 1, 0],
} as const satisfies Record<string, GuideVector>;
export type Direction = keyof typeof DIRECTIONS;

export const DEFAULT_DISTANCE = 60;

const tidy = (n: number) => Math.round(n * 1000) / 1000 || 0;

export function defaultPath(direction: Direction = "down", distance = DEFAULT_DISTANCE): GuideVector[] {
  return setSimple([[0, 0, 0], [0, 0, 0]], direction, distance);
}

/** `null`: the simple control can't show this path. */
export function readSimple(path: GuideVector[]): { direction: Direction; distance: number } | null {
  if (path.length !== 2) return null;
  const [start, end] = path;
  const offset = [0, 1, 2].map((a) => start[a] - end[a]);
  const off = offset.filter((v) => Math.abs(v) > 1e-6);
  if (off.length > 1) return null;
  if (off.length === 0) return { direction: "down", distance: 0 };
  const direction = (Object.keys(DIRECTIONS) as Direction[]).find((d) =>
    DIRECTIONS[d].every((v, a) => Math.abs(v * Math.abs(off[0]) - offset[a]) < 1e-6),
  )!;
  return { direction, distance: tidy(Math.abs(off[0])) };
}

/** Keeps where the part comes to rest. */
export function setSimple(path: GuideVector[], direction: Direction, distance: number): GuideVector[] {
  const end = path[path.length - 1];
  const from = DIRECTIONS[direction];
  return [end.map((v, a) => tidy(v + from[a] * distance)) as GuideVector, end];
}

/** Unit vector along which the start lies from the next point; up when it doesn't. */
export function startAxis(path: GuideVector[] | undefined): GuideVector {
  if (!path || path.length < 2) return [0, 0, 1];
  const offset = [0, 1, 2].map((a) => path[0][a] - path[1][a]) as GuideVector;
  const length = Math.hypot(...offset);
  return length < 1e-6 ? [0, 0, 1] : (offset.map((v) => v / length) as GuideVector);
}

/** The path with its first point shifted, to half a millimetre. */
export function moveStart(path: GuideVector[], delta: GuideVector): GuideVector[] {
  const start = path[0].map((v, a) => (delta[a] ? Math.round((v + delta[a]) * 2) / 2 || 0 : v)) as GuideVector;
  // On the point it moves to, the direction would be lost: half a millimetre short.
  if (path[1] && start.every((v, a) => Math.abs(v - path[1][a]) < 0.5)) {
    const axis = startAxis(path);
    return [path[1].map((v, a) => tidy(v + axis[a] / 2)) as GuideVector, ...path.slice(1)];
  }
  return [start, ...path.slice(1)];
}

export const samePath = (a: GuideVector[], b: GuideVector[]) =>
  a.length === b.length && a.every((p, i) => p.every((v, k) => v === b[i][k]));

/** How a CAD file sits in its part's frame: a point p of the file is at
 * `rotation * (unit * p) + seat`; seat at 0, z out of the hole. */
import * as THREE from "three";

import type { GuideVector, HardwareCadPose, HardwareShape } from "@/api/types";

export const DIRECTIONS = ["+x", "+y", "+z", "-x", "-y", "-z"] as const;
export type Direction = (typeof DIRECTIONS)[number];

const AXES = { x: 0, y: 1, z: 2 };
const vector = (d: Direction) => new THREE.Vector3().setComponent(AXES[d[1] as keyof typeof AXES], d[0] === "-" ? -1 : 1);
const UP = new THREE.Vector3(0, 0, 1);
const quaternion = (r: HardwareCadPose["rotation"]) => new THREE.Quaternion(...r);
const tuple = (q: THREE.Quaternion) => q.normalize().toArray() as HardwareCadPose["rotation"];

/** The file's axis that points out of the hole; `null`: none of them. */
export function upOf(rotation: HardwareCadPose["rotation"]): Direction | null {
  const file = UP.clone().applyQuaternion(quaternion(rotation).invert());
  return DIRECTIONS.find((d) => file.dot(vector(d)) > 0.999) ?? null;
}

export const pointUp = (d: Direction) => tuple(new THREE.Quaternion().setFromUnitVectors(vector(d), UP));

/** A quarter turn about the hole's axis. */
export const turned = (rotation: HardwareCadPose["rotation"]) =>
  tuple(new THREE.Quaternion().setFromAxisAngle(UP, Math.PI / 2).multiply(quaternion(rotation)));

export const flipped = (rotation: HardwareCadPose["rotation"]) =>
  tuple(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), Math.PI).multiply(quaternion(rotation)));

export const millimetres = (unit: HardwareCadPose["unit"]) => (unit === "inch" ? 25.4 : 1);

/** Where the shape starts along the axis. */
export function bottomOf(shape: HardwareShape | null | undefined): number {
  const ends = (shape?.solids ?? []).flatMap((s) => (s.kind === "box" ? [s.z - s.size[2] / 2] : s.profile.map(([, z]) => z)));
  return ends.length ? Math.min(...ends) : 0;
}

/** Centred on the axis, ending where the shape does; after a new orientation. */
export function seatFor(object: THREE.Object3D, pose: HardwareCadPose, shape: HardwareShape | null | undefined): GuideVector {
  const copy = object.clone(true);
  const posed = new THREE.Group().add(copy);
  posed.quaternion.copy(quaternion(pose.rotation));
  posed.scale.setScalar(millimetres(pose.unit));
  posed.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(posed, true);
  const round = (n: number) => Number(n.toFixed(3)) || 0;
  return [round(-(box.min.x + box.max.x) / 2), round(-(box.min.y + box.max.y) / 2), round(bottomOf(shape) - box.min.z)];
}

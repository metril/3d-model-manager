/** Camera poses between assembly coordinates and the world. `matrix` maps the
 * assembly frame to the world (rotation, uniform scale, translation). Lazy
 * chunk only (three.js). */
import * as THREE from "three";

import type { FullCameraPose } from "@/components/viewer/guide/playback";
import type { GuideVector } from "@/api/types";

export interface WorldPose {
  target: THREE.Vector3;
  /** Unit, from the target to the camera. */
  direction: THREE.Vector3;
  up: THREE.Vector3;
  distance: number;
}

const Y = new THREE.Vector3(0, 1, 0);
const POLE = 0.999;
/** Radians off the pole, enough for `lookAt` and orbit controls to keep `up`. */
const NUDGE = 1e-3;

export function poseToWorld(pose: FullCameraPose, matrix: THREE.Matrix4): WorldPose {
  const target = new THREE.Vector3(...pose.target).applyMatrix4(matrix);
  const direction = new THREE.Vector3(...pose.direction).transformDirection(matrix);
  let up = new THREE.Vector3(...pose.up).transformDirection(matrix);
  if (Math.abs(direction.dot(Y)) > POLE) {
    // Looking straight up or down, the controls keep Y as up: lean the camera
    // off the pole so that the wanted up is at the top of the screen.
    const flat = up.clone().setY(0);
    if (flat.lengthSq() < 1e-6) flat.set(0, 0, -1);
    direction.addScaledVector(flat.normalize(), -Math.sign(direction.y) * NUDGE).normalize();
    up = Y.clone();
  } else if (up.lengthSq() < 0.5 || Math.abs(up.dot(direction)) > POLE) {
    up = Y.clone();
  }
  return { target, direction, up, distance: pose.distance * matrix.getMaxScaleOnAxis() };
}

export function worldToPose(
  position: THREE.Vector3,
  target: THREE.Vector3,
  screenUp: THREE.Vector3,
  matrix: THREE.Matrix4,
): FullCameraPose {
  const inverse = matrix.clone().invert();
  const offset = position.clone().sub(target);
  const vector = (v: THREE.Vector3): GuideVector => [v.x, v.y, v.z];
  return {
    direction: vector(offset.clone().transformDirection(inverse)),
    up: vector(screenUp.clone().transformDirection(inverse)),
    target: vector(target.clone().applyMatrix4(inverse)),
    distance: offset.length() / matrix.getMaxScaleOnAxis(),
  };
}

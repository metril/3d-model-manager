/** Camera poses between assembly coordinates and the world. `matrix` maps the
 * assembly frame to the world (rotation, uniform scale, translation). Lazy
 * chunk only (three.js). */
import * as THREE from "three";

import type { FullCameraPose } from "@/components/viewer/guide/playback";
import type { GuideCamera, GuideVector } from "@/api/types";
import type { Box } from "@/components/viewer/assembly/assemblyMath";
import { unionBoxes } from "@/components/viewer/assembly/assemblyMath";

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

/** The view of an action without a camera; the server's pictures use it too. */
export const DEFAULT_CAMERA: GuideCamera = { direction: [0.55, -0.63, 0.55] };

/** A fitted view's parts take this much across, and keep this much of the
 * height clear above and below. A viewer wide enough for the full toolbar has
 * it along the bottom; a narrower one has a two-line label and buttons on top. */
const FILL = 0.8;
const CLEAR = 0.08;
const TOOLBAR_PX = 66;
const TOP_BAR_PX = 40;
const WIDE_PX = 480;

/** A saved `distance` is for a square frame: a narrower viewer moves back until
 * the same square shows. `aspect` is width over height. */
export const viewDistance = (square: number, aspect: number) => square / Math.min(1, aspect);
export const squareDistance = (distance: number, aspect: number) => distance * Math.min(1, aspect);

/** What a camera leaves out. Without a distance, the corners of `boxes` fit a
 * viewer of this size. Without a target either, it is the point that centres
 * them in the frame: with this wide a field of view, aiming at their middle
 * would leave the far half small and the near half against the toolbar. */
export function frameView(
  camera: GuideCamera,
  boxes: Box[],
  { width, height }: { width: number; height: number },
  fovDeg: number,
): FullCameraPose {
  const all = unionBoxes(boxes) ?? { min: [0, 0, 0], max: [0, 0, 0] };
  const up = camera.up ?? [0, 0, 1];
  const middle = camera.target ?? (all.min.map((low, i) => (low + all.max[i]) / 2) as GuideVector);
  const aspect = width / height;
  const { direction } = camera;
  if (camera.distance) return { direction, up, target: middle, distance: viewDistance(camera.distance, aspect) };
  const back = new THREE.Vector3(...direction).normalize();
  // Looking along `up`, another one: from above, the front stays at the bottom.
  const right = new THREE.Vector3();
  for (const candidate of [up, [0, 0, 1], [0, 1, 0]] as GuideVector[]) {
    if (right.crossVectors(new THREE.Vector3(...candidate), back).lengthSq() > 1e-6) break;
  }
  right.normalize();
  const top = new THREE.Vector3().crossVectors(back, right);
  const half = Math.tan((fovDeg * Math.PI) / 360);
  const origin = new THREE.Vector3(...middle);
  // The share of the height that each bar takes, and how far out from the
  // middle of the view each edge of the clear area lies.
  const bar = (px: number) => Math.max(px / height, CLEAR);
  const [over, under] = width >= WIDE_PX ? [CLEAR, bar(TOOLBAR_PX)] : [bar(TOP_BAR_PX), CLEAR];
  const across = half * aspect * FILL;
  const sides = [
    { axis: right, above: across, below: across, high: -Infinity, low: -Infinity },
    { axis: top, above: half * (1 - 2 * over), below: half * (1 - 2 * under), high: -Infinity, low: -Infinity },
  ];
  const corner = new THREE.Vector3();
  let nearest = -Infinity;
  for (const { min, max } of boxes) {
    for (let i = 0; i < 8; i++) {
      corner.set((i & 1 ? max : min)[0], (i & 2 ? max : min)[1], (i & 4 ? max : min)[2]).sub(origin);
      const depth = corner.dot(back);
      nearest = Math.max(nearest, depth);
      // A corner is inside while `x - shift <= above * (distance - depth)` and
      // `shift - x <= below * (distance - depth)`.
      for (const side of sides) {
        const x = corner.dot(side.axis);
        side.high = Math.max(side.high, x + side.above * depth);
        side.low = Math.max(side.low, -x + side.below * depth);
      }
    }
  }
  // A given target stays in the middle of the frame.
  const need = sides.map((s) =>
    camera.target ? Math.max(s.high / s.above, s.low / s.below) : (s.high + s.low) / (s.above + s.below),
  );
  const distance = Math.max(1, nearest + 1, ...need);
  const target = origin.clone();
  if (!camera.target && boxes.length) {
    // Midway between the shifts that keep the far corners in.
    for (const s of sides)
      target.addScaledVector(s.axis, (s.high - s.above * distance - s.low + s.below * distance) / 2);
  }
  return { direction, up, target: [target.x, target.y, target.z], distance };
}

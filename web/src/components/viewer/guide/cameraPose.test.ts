import * as THREE from "three";
import { describe, expect, it } from "vitest";

import { poseToWorld, worldToPose } from "./cameraPose";
import type { FullCameraPose } from "./playback";

/** As the viewer builds it: scale, shift, then Z-up turned Y-up. */
const matrix = new THREE.Matrix4()
  .makeScale(0.01, 0.01, 0.01)
  .multiply(new THREE.Matrix4().makeTranslation(-20, 0, 35))
  .multiply(new THREE.Matrix4().makeRotationX(-Math.PI / 2));

function roundTrip(pose: FullCameraPose) {
  const world = poseToWorld(pose, matrix);
  const position = world.target.clone().addScaledVector(world.direction, world.distance);
  const camera = new THREE.PerspectiveCamera();
  camera.position.copy(position);
  camera.up.copy(world.up);
  camera.lookAt(world.target);
  const screenUp = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);
  return { world, back: worldToPose(position, world.target, screenUp, matrix) };
}

const near = (a: number[], b: number[]) => a.forEach((n, i) => expect(n).toBeCloseTo(b[i], 2));

describe("camera pose", () => {
  it("maps Z up to the world's Y", () => {
    const { world } = roundTrip({ direction: [0, -1, 0], up: [0, 0, 1], target: [0, 0, 10], distance: 100 });
    near(world.direction.toArray(), [0, 0, 1]);
    near(world.up.toArray(), [0, 1, 0]);
    near(world.target.toArray(), [-0.2, 0.1, 0.35]);
    expect(world.distance).toBeCloseTo(1);
  });

  it.each<[string, FullCameraPose]>([
    ["level", { direction: [1, 0, 0], up: [0, 0, 1], target: [1, 2, 3], distance: 80 }],
    ["rolled", { direction: [1, 0, 0], up: [0, 1, 0], target: [1, 2, 3], distance: 80 }],
    ["top", { direction: [0, 0, 1], up: [0, 1, 0], target: [0, 0, 0], distance: 50 }],
    ["top, turned", { direction: [0, 0, 1], up: [1, 0, 0], target: [0, 0, 0], distance: 50 }],
    ["bottom", { direction: [0, 0, -1], up: [0, 1, 0], target: [0, 0, 0], distance: 50 }],
  ])("round-trips %s", (_, pose) => {
    const { back } = roundTrip(pose);
    near(back.direction, pose.direction);
    near(back.up, pose.up);
    near(back.target, pose.target);
    expect(back.distance).toBeCloseTo(pose.distance);
  });
});

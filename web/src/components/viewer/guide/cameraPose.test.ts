import * as THREE from "three";
import { describe, expect, it } from "vitest";

import { frameView, poseToWorld, squareDistance, worldToPose } from "./cameraPose";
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

describe("frameView", () => {
  const box = { min: [-10, -10, -10] as [number, number, number], max: [10, 10, 10] as [number, number, number] };
  const front = { direction: [0, -1, 0] as [number, number, number] };

  it("fills most of the tighter side with the parts", () => {
    const { distance, target } = frameView(front, [box], { width: 1200, height: 600 }, 75);
    expect(target[0]).toBeCloseTo(0);
    expect(Math.abs(target[2])).toBeLessThan(1);
    // The near face's half height over half the frame's height there.
    const fill = 10 / ((distance - 10) * Math.tan((75 * Math.PI) / 360));
    expect(fill).toBeGreaterThanOrEqual(0.75);
    expect(fill).toBeLessThanOrEqual(0.9);
  });

  it("centres what it fits, seen from a corner", () => {
    const view = frameView({ direction: [1, -1, 1] }, [box], { width: 400, height: 600 }, 75);
    const camera = new THREE.PerspectiveCamera(75, 400 / 600);
    const back = new THREE.Vector3(...view.direction).normalize();
    camera.position.set(...view.target).addScaledVector(back, view.distance);
    camera.up.set(0, 0, 1);
    camera.lookAt(...view.target);
    camera.updateMatrixWorld();
    const points = Array.from({ length: 8 }, (_, i) =>
      new THREE.Vector3((i & 1 ? 10 : -10), (i & 2 ? 10 : -10), (i & 4 ? 10 : -10)).project(camera),
    );
    for (const axis of ["x", "y"] as const) {
      const at = points.map((p) => p[axis]);
      expect((Math.max(...at) + Math.min(...at)) / 2).toBeCloseTo(0, 1);
    }
    expect(Math.max(...points.map((p) => Math.abs(p.x)))).toBeGreaterThan(0.75);
  });

  it("keeps clear of the toolbar", () => {
    const view = frameView(front, [box], { width: 800, height: 400 }, 75);
    const half = Math.tan((75 * Math.PI) / 360) * (view.distance - 10);
    // The near face's lower edge, in pixels from the bottom.
    expect((1 - (10 + view.target[2]) / half) * 200).toBeGreaterThanOrEqual(65);
  });

  it("keeps a saved distance's square in a narrow viewer", () => {
    const pose = frameView({ ...front, distance: 100 }, [box], { width: 300, height: 600 }, 75);
    expect(pose.distance).toBe(200);
    expect(squareDistance(pose.distance, 0.5)).toBe(100);
    expect(frameView({ ...front, distance: 100 }, [box], { width: 900, height: 600 }, 75).distance).toBe(100);
  });
});

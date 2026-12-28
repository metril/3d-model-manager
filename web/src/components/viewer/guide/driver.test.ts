import * as THREE from "three";
import type { RootState } from "@react-three/fiber";
import { expect, it, vi } from "vitest";

import type { AssemblySceneModel } from "@/components/viewer/assembly/useAssemblyView";
import { createGuideDriver } from "./driver";
import { action, guide } from "./fixtures.test-util";
import { flattenGuide } from "./guideMath";
import { createGuidePlayback } from "./playback";

const actions = flattenGuide(guide([action("a"), action("b")], [action("c")]));

function setup() {
  const playback = createGuidePlayback(() => false);
  playback.setActions(actions);
  const camera = new THREE.PerspectiveCamera();
  camera.position.set(0, 0, 500);
  const target = new THREE.Vector3();
  // Coasting after a drag, as damped orbit controls do: each update moves a bit.
  let coast = 0;
  const controls = {
    target,
    maxDistance: 0,
    enableDamping: true,
    update() {
      camera.position.x += controls.enableDamping ? coast / 2 : coast;
      coast = controls.enableDamping ? coast / 2 : 0;
    },
  };
  const drag = () => (coast = 100);
  const state = { camera, controls, size: { width: 1000, height: 900 }, invalidate: () => {} };
  const child = new THREE.Group();
  child.name = "1";
  child.add(new THREE.Object3D()); // loaded
  const group = new THREE.Group().add(child);
  const driver = createGuideDriver(playback, () => state as unknown as RootState, { current: group });
  /** As React would after a `show`: the scene of the action now playing. */
  const show = (id: string, x = 0) => {
    playback.show(id, { play: false });
    driver.update(
      {
        box: { min: [0, 0, 0], max: [10, 10, 10] },
        shift: [0, 0, 0],
        guide: {
          actions,
          run: playback.getSnapshot().run,
          camera: null,
          duration: 1,
          motions: new Map([[1, { phase: "new", path: [[x, 0, 0]] }]]),
          boxes: [{ min: [x, 0, 0], max: [x + 10, 10, 10] }],
        },
      } as unknown as AssemblySceneModel,
      { refresh: () => {} },
    );
    driver.restart();
    // Reduced motion is off in jsdom: skip past the flight.
    const now = performance.now;
    driver.frame();
    performance.now = () => now.call(performance) + 5000;
    driver.frame();
    performance.now = now;
  };
  return { playback, camera, target, child, driver, show, drag, group, state };
}

it("frames an action without a camera in the default view", () => {
  const { camera, target, show } = setup();
  show("a", 100);
  expect(target.x).toBeCloseTo(105, -1);
  const direction = camera.position.clone().sub(target).normalize();
  // Z up in the assembly; this group is not turned.
  expect(direction.y).toBeCloseTo(-0.63, 1);
});

it("leaves a turned view alone until the step changes", () => {
  const { camera, target, show } = setup();
  show("a");
  camera.position.set(300, 0, 0);
  show("b", 100);
  expect(camera.position.toArray()).toEqual([300, 0, 0]);
  show("b", 100);
  expect(camera.position.toArray()).toEqual([300, 0, 0]);
  show("c", 100);
  expect(target.x).toBeCloseTo(105, -1);
});

it("does not take a coasting drag for a turn after the flight", () => {
  const { target, show, drag } = setup();
  drag();
  show("a");
  show("b", 100);
  expect(target.x).toBeCloseTo(105, -1);
});

it("does not apply the old motions once a tick has moved on", () => {
  const { playback, child, driver, show } = setup();
  show("a", 7);
  expect(child.position.x).toBe(7);
  playback.play();
  // The action just ended goes on to "b" within this tick.
  playback.seek(0);
  child.position.x = 3;
  playback.tick = () => playback.show("b");
  driver.update(
    { guide: { run: playback.getSnapshot().run, actions, motions: new Map([[1, { phase: "new", path: [[7, 0, 0]] }]]) } } as unknown as AssemblySceneModel,
    { refresh: () => {} },
  );
  driver.frame();
  expect(child.position.x).toBe(3);
});

it("aims again when the scene is scaled or narrowed after the flight", () => {
  const { camera, target, show, group, driver, state } = setup();
  show("a", 100);
  const far = camera.position.distanceTo(target);
  group.scale.setScalar(0.5);
  driver.frame();
  driver.frame();
  expect(target.x).toBeCloseTo(52.5, -1);
  expect(camera.position.distanceTo(target)).toBeCloseTo(far / 2);
  state.size = { width: 300, height: 600 };
  driver.frame();
  driver.frame();
  expect(camera.position.distanceTo(target)).toBeGreaterThan(far / 2);
});

it("waits only once for a part that is never measured", () => {
  const { playback, camera, driver } = setup();
  let time = 0;
  const clock = vi.spyOn(performance, "now").mockImplementation(() => time);
  const run = (id: string) => {
    playback.show(id, { play: false });
    driver.update(
      {
        box: { min: [0, 0, 0], max: [10, 10, 10] },
        shift: [0, 0, 0],
        instances: [{ id: 1, box: null }],
        guide: { actions, run: playback.getSnapshot().run, camera: null, duration: 1, motions: new Map(), boxes: [] },
      } as unknown as AssemblySceneModel,
      { refresh: () => {} },
    );
    driver.restart();
    driver.frame();
  };
  const at = () => camera.position.toArray();
  const before = at();
  run("a");
  expect(at()).toEqual(before);
  time = 6000;
  driver.frame();
  time = 7000;
  driver.frame();
  expect(at()).not.toEqual(before);

  camera.position.set(0, 0, 500);
  run("c");
  time = 8000;
  driver.frame();
  expect(at()).not.toEqual([0, 0, 500]);
  clock.mockRestore();
});

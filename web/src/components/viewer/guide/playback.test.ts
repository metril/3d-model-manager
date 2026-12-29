import { beforeEach, expect, it, vi } from "vitest";

import { action, guide } from "./fixtures.test-util";
import { flattenGuide } from "./guideMath";
import { createGuidePlayback } from "./playback";

beforeEach(() => localStorage.clear());

it("plays one action and stops at its end", () => {
  const playback = createGuidePlayback(() => false);
  const shown = vi.fn();
  const seen: number[] = [];
  playback.setOnShow(shown);
  playback.onProgress((p) => seen.push(p));
  playback.show("a");
  expect(playback.getSnapshot()).toMatchObject({ actionId: "a", playing: true, run: 1 });
  expect(shown).toHaveBeenCalled();
  playback.tick(1000, 1);
  playback.tick(1100, 1);
  expect(playback.getProgress()).toBeCloseTo(0.1);
  playback.setSpeed(2);
  playback.tick(1200, 1);
  expect(playback.getProgress()).toBeCloseTo(0.3);
  // A stall doesn't skip ahead.
  playback.tick(60_000, 1);
  expect(playback.getProgress()).toBeCloseTo(0.8);
  playback.tick(61_000, 1);
  expect(playback.getProgress()).toBe(1);
  expect(playback.getSnapshot().playing).toBe(false);
  expect(seen.at(-1)).toBe(1);
  playback.play();
  expect(playback.getSnapshot()).toMatchObject({ playing: true, run: 2 });
  expect(playback.getProgress()).toBe(0);
});

it("pauses, seeks and resumes without restarting", () => {
  const playback = createGuidePlayback(() => false);
  playback.show("a");
  playback.seek(0.4);
  expect(playback.getSnapshot().playing).toBe(false);
  playback.play();
  playback.tick(0, 1);
  expect(playback.getProgress()).toBe(0.4);
  expect(playback.getSnapshot().run).toBe(1);
  playback.stop();
  expect(playback.getSnapshot()).toMatchObject({ actionId: null, playing: false });
});

it("steps through the step with reduced motion, holding each end", () => {
  const playback = createGuidePlayback(() => true);
  playback.setActions(flattenGuide(guide([action("a"), action("b")], [action("c")])));
  playback.show("a");
  expect(playback.getProgress()).toBe(1);
  expect(playback.getSnapshot().playing).toBe(true);
  for (let t = 0; t <= 1400; t += 200) playback.tick(t, 1);
  expect(playback.getSnapshot().actionId).toBe("a");
  playback.tick(1600, 1);
  expect(playback.getSnapshot().actionId).toBe("b");
  // The step's last action is not held.
  playback.tick(1800, 1);
  expect(playback.getSnapshot()).toMatchObject({ actionId: "b", playing: false });
  expect(playback.getProgress()).toBe(1);
});

it("plays on to the end of the step, then starts the step again", () => {
  const playback = createGuidePlayback(() => false);
  playback.setActions(flattenGuide(guide([action("a"), action("b")], [action("c")])));
  playback.show("a");
  const finish = (from: number) => {
    for (let t = from; t < from + 2000; t += 200) playback.tick(t, 1);
  };
  finish(0);
  expect(playback.getSnapshot()).toMatchObject({ actionId: "b", playing: true, run: 2 });
  finish(5000);
  expect(playback.getSnapshot()).toMatchObject({ actionId: "b", playing: false });
  playback.play();
  expect(playback.getSnapshot()).toMatchObject({ actionId: "a", playing: true });
});

const two = () => {
  const actions = flattenGuide(guide());
  const playback = createGuidePlayback(() => false);
  playback.setActions(actions);
  return { playback, actions };
};
/** Frames 0.25 s apart, enough to finish an action of 1 s. */
const finish = (playback: ReturnType<typeof createGuidePlayback>, from: number) => {
  for (let i = 0; i < 6; i++) playback.tick(from + i * 250, 1);
};

it("stops at the end of a picked action, also after another is picked while it plays", () => {
  const { playback, actions } = two();
  const [a, b] = actions.map((x) => x.action.id);
  playback.show(a, { only: true });
  playback.tick(0, 1);
  playback.tick(250, 1);
  playback.show(b, { only: true });
  expect([playback.getSnapshot().actionId, playback.getProgress()]).toEqual([b, 0]);
  playback.show(a, { only: true });
  finish(playback, 1000);
  expect(playback.getSnapshot()).toMatchObject({ actionId: a, playing: false });
  expect(playback.getProgress()).toBe(1);
  // Play runs on through the step.
  playback.play();
  expect(playback.getSnapshot()).toMatchObject({ actionId: b, playing: true });
});

it("marks what is pointed at and what is pressed", () => {
  const playback = createGuidePlayback(() => false);
  playback.hover(["item:x"]);
  expect(playback.getSnapshot().hovered).toEqual(["item:x"]);
  playback.pin(["item:x"]);
  expect(playback.getSnapshot()).toMatchObject({ pinned: ["item:x"], hovered: [] });
  playback.pin(["item:x"]);
  expect(playback.getSnapshot().pinned).toEqual([]);
});

it("remembers the speed picked last, and ignores one it doesn't offer", () => {
  createGuidePlayback().setSpeed(0.5);
  expect(createGuidePlayback().getSnapshot().speed).toBe(0.5);
  localStorage.setItem("guide-speed", "7");
  expect(createGuidePlayback().getSnapshot().speed).toBe(1);
});

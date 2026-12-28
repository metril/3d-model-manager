import { describe, expect, it } from "vitest";

import {
  actionDuration,
  actionFrame,
  easeInOut,
  flattenGuide,
  guidePose,
  pathLength,
  samplePath,
  visibleBounds,
} from "./guideMath";
import { action, guide } from "./fixtures.test-util";

const components = [{ id: "base" }, { id: "cover", placements: [{}, {}] }, { id: "bar" }, { id: "frame" }];

const actions = flattenGuide(
  guide(
    [
      action("a1", { adds: [{ component: "base" }] }),
      action("a2", { moves: [{ component: "bar", path: [[0, 0, 40], [5.5, 0, 0]] }] }),
    ],
    [
      action("a3", { moves: [{ component: "cover", placements: [1], path: [[4, 0, 60], [4, 0, 0], [0, 0, 0]] }] }),
      action("a4", { moves: [{ component: "bar", path: [[5.5, 0, 0], [0, 0, 0]] }] }),
    ],
  ),
);

const pose = (index: number, progress: number) => guidePose(components, actions, index, progress);
const of = (index: number, progress: number, id: string, p = 0) => pose(index, progress).get(id)![p];

describe("flattenGuide", () => {
  it("orders actions across sections and steps", () => {
    expect(actions.map((a) => [a.action.id, a.step.id, a.index, a.inStep])).toEqual([
      ["a1", "step0", 0, 0],
      ["a2", "step0", 1, 1],
      ["a3", "step1", 2, 0],
      ["a4", "step1", 3, 1],
    ]);
    expect(flattenGuide(null)).toEqual([]);
  });
});

describe("visibility", () => {
  it("shows a placement from the first action naming it", () => {
    expect(of(0, 0, "base")).toMatchObject({ phase: "new", visible: true });
    expect(of(0, 0, "bar")).toMatchObject({ phase: "hidden", visible: false });
    expect(of(1, 0, "base").phase).toBe("fitted");
    expect(of(1, 0, "bar").phase).toBe("new");
  });

  it("keeps a component no action names on stage", () => {
    for (let i = 0; i < actions.length; i++) expect(of(i, 0.5, "frame")).toMatchObject({ visible: true, phase: "fitted" });
  });

  it("handles placement subsets", () => {
    expect(of(2, 0, "cover", 1).phase).toBe("new");
    // Never named, though its component is: there from the start.
    for (let i = 0; i < actions.length; i++) expect(of(i, 0, "cover", 0).phase).toBe("fitted");
    expect(of(0, 0, "cover", 1).phase).toBe("hidden");
    expect(of(3, 0, "cover", 1).phase).toBe("fitted");
  });

  it("ignores stale references", () => {
    const stale = flattenGuide(
      guide([
        action("x", {
          adds: [{ component: "gone" }, { component: "base", placements: [7, -1] }],
          moves: [{ component: "gone", path: [[1, 1, 1], [0, 0, 0]] }],
        }),
      ]),
    );
    const frame = actionFrame(components, stale, 0);
    expect(frame.has("gone")).toBe(false);
    expect(frame.get("base")![0].phase).toBe("fitted");
    expect(() => guidePose(components, stale, 99, 1)).not.toThrow();
    expect(() => guidePose(components, stale, -1, 0)).not.toThrow();
  });
});

describe("offsets", () => {
  it("rests where the latest earlier path ended, across repeated moves", () => {
    expect(of(1, 1, "bar").offset).toEqual([5.5, 0, 0]);
    expect(of(2, 0.3, "bar").offset).toEqual([5.5, 0, 0]);
    expect(of(3, 0, "bar").offset).toEqual([5.5, 0, 0]);
    expect(of(3, 1, "bar").offset).toEqual([0, 0, 0]);
  });

  it("follows the path of the current action only", () => {
    expect(of(2, 0, "cover", 1).offset).toEqual([4, 0, 60]);
    expect(of(2, 1, "cover", 1).offset).toEqual([0, 0, 0]);
  });

  it("samples at constant speed over the whole path, eased overall", () => {
    const path: [number, number, number][] = [[4, 0, 60], [4, 0, 0], [0, 0, 0]];
    expect(pathLength(path)).toBe(64);
    expect(samplePath(path, 0.5)).toEqual([4, 0, 28]);
    const [x, , z] = samplePath(path, 0.25);
    expect(x).toBe(4);
    expect(z).toBeCloseTo(60 - 64 * easeInOut(0.25));
    expect(samplePath(path, -1)).toEqual([4, 0, 60]);
    expect(samplePath(path, 2)).toEqual([0, 0, 0]);
  });

  it("survives still and one-point paths", () => {
    expect(samplePath([[1, 2, 3]], 0.4)).toEqual([1, 2, 3]);
    expect(samplePath([[1, 2, 3], [1, 2, 3]], 0.4)).toEqual([1, 2, 3]);
    expect(samplePath([[0, 0, 0], [0, 0, 0], [10, 0, 0]], 0.5)).toEqual([5, 0, 0]);
  });
});

it("times an action by its longest path", () => {
  expect(actionDuration(actionFrame(components, actions, 0))).toBe(0.8);
  expect(actionDuration(actionFrame(components, actions, 2))).toBeCloseTo(64 / 60);
});

it("bounds what shows, over the whole motion, in assembly coordinates", () => {
  // Y-up scene box of a 10 x 20 x 30 (Z-up) part, centred and grounded.
  const box = { min: [-5, 0, -10] as [number, number, number], max: [5, 30, 10] as [number, number, number] };
  const shift: [number, number, number] = [-5, 0, 10];
  const instances = [
    { componentId: "bar", index: 0, box },
    { componentId: "cover", index: 1, box: { min: box.min, max: [500, 500, 500] as [number, number, number] } },
  ];
  // bar moves from z+40 to x+5.5; cover's placement 1 is hidden.
  expect(visibleBounds(instances, shift, actionFrame(components, actions, 1))).toEqual({
    min: [0, 0, 0],
    max: [15.5, 20, 70],
  });
});

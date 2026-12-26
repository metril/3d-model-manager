import { describe, expect, it } from "vitest";

import {
  applyPlacement,
  buildInstances,
  componentPose,
  componentsUnder,
  findView,
  placedBox,
  toYUp,
  viewSteps,
} from "@/components/viewer/assembly/assemblyMath";
import { assembly, component } from "@/components/viewer/assembly/fixtures.test-util";

const doc = assembly();
const view = doc.views[0];

describe("frames", () => {
  it("turns Z-up mm into the Y-up scene", () => {
    expect(toYUp([1, 2, 3])).toEqual([1, 3, -2]);
    expect(toYUp([0, 0, 0])).toEqual([0, 0, 0]);
  });

  it("applies rotation then position", () => {
    const quarterZ = [0, 0, Math.SQRT1_2, Math.SQRT1_2] as [number, number, number, number];
    const p = applyPlacement([1, 0, 0], { position: [0, 0, 5], rotation: quarterZ });
    expect(p.map((v) => Math.round(v * 1e6) / 1e6 + 0)).toEqual([0, 1, 5]);
  });

  it("measures a placed box in the scene frame", () => {
    const box = placedBox([[0, 0, 0], [10, 20, 30]], { position: [100, 0, 0], rotation: [0, 0, 0, 1] });
    expect(box).toEqual({ min: [100, 0, -20], max: [110, 30, 0] });
  });

  it("centres the assembled box on the ground, one copy per placement", () => {
    const repeated = component("leg", {
      placements: [
        { position: [0, 0, -5], rotation: [0, 0, 0, 1] },
        { position: [90, 0, -5], rotation: [0, 0, 0, 1] },
      ],
    });
    const whole = component("whole", { ref: { path: "b.stl", part: null }, node: null, blob_hash: "w" });
    const gone = component("gone", { status: "missing" });
    const built = buildInstances([repeated, whole, gone], () => "/whole");
    expect(built.instances.map((i) => [i.id, i.componentId, i.node, i.url])).toEqual([
      [-1, "leg", "p0000", "/api/blobs/h/parts.glb?v=1"],
      [-2, "leg", "p0000", "/api/blobs/h/parts.glb?v=1"],
      [-3, "whole", null, "/whole"],
    ]);
    expect(built.box).toEqual({ min: [-50, 0, -10], max: [50, 35, 10] });
    expect(built.shift).toEqual([-50, 5, 10]);
  });
});

describe("views", () => {
  it("falls back to the first view", () => {
    expect(findView(doc, "nope")?.id).toBe("build");
    expect(findView(assembly({ views: [] }), "build")).toBeUndefined();
  });

  it("scales a move by the slider", () => {
    expect(componentPose(view, "base", 0.5, null)).toEqual({ offset: [40, 0, 0], hidden: false });
    expect(componentPose(view, "base", 0, null).offset).toEqual([0, 0, 0]);
    expect(componentPose(view, "other", 1, null).offset).toEqual([0, 0, 0]);
  });

  it("steps: earlier home, current follows the slider, later hidden", () => {
    expect(viewSteps(view)).toEqual([1, 2]);
    expect(componentPose(view, "base", 1, 2)).toEqual({ offset: [0, 0, 0], hidden: false });
    expect(componentPose(view, "lid", 1, 2)).toEqual({ offset: [0, 0, 40], hidden: false });
    expect(componentPose(view, "lid", 1, 1).hidden).toBe(true);
  });

  it("keeps a part without a step at home while stepping", () => {
    const unstepped = { id: "v", name: "v", moves: [{ component: "lid", direction: [0, 0, 1] as [number, number, number], distance: 4 }] };
    expect(componentPose(unstepped, "lid", 1, 1)).toEqual({ offset: [0, 0, 0], hidden: false });
  });

  it("finds the components under a nested group", () => {
    const groups = [
      { id: "inner", name: "i", parent: "outer" },
      { id: "outer", name: "o", parent: null },
    ];
    expect(componentsUnder("outer", "group", groups, [component("a", { group: "inner" }), component("b")])).toEqual(["a"]);
  });
});

describe("whole files only", () => {
  const whole = (id: string, x: number) =>
    component(id, {
      ref: { path: `${id}.stl`, part: null },
      node: null,
      bbox: null,
      placements: [{ position: [x, 0, 0], rotation: [0, 0, 0, 1] }],
    });
  const parts = [whole("a", 0), whole("b", 200)];
  const url = (c: { id: string }) => `/${c.id}`;

  it("has no frame until the files are measured", () => {
    expect(buildInstances(parts, url)).toMatchObject({ box: null, shift: [0, 0, 0] });
  });

  it("is centred and grounded, Y-up, once they are", () => {
    const box: [[number, number, number], [number, number, number]] = [[0, 0, -5], [10, 20, 30]];
    const built = buildInstances(parts, url, new Map([["/a", box], ["/b", box]]));
    expect(built.shift).toEqual([-105, 5, 10]);
    expect(built.box).toEqual({ min: [-105, 0, -10], max: [105, 35, 10] });
  });
});

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";
import * as THREE from "three";

import type { GuidePlace, HardwareOut, HardwareShape } from "@/api/types";
import { actionDuration, actionFrame, type FlatAction } from "@/components/viewer/guide/guideMath";
import { batchPieces, drawnKit, isMarked, turnAt, pieceBoxes, withSlides, type StagePlace } from "@/components/viewer/guide/hardware";
import { cadGeometry, pieceRotation, shapeGeometry } from "@/components/viewer/guide/hardwareGeometry";

// Read when it runs: the image is built without backend/.
const snapshot = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../../backend/tests/snapshots/hardware_mesh.json"), "utf8"),
);

const shape = (r: number): HardwareShape => ({
  length: 8,
  tone: "steel",
  solids: [{ kind: "lathe", sides: 32, profile: [[0, -8], [r, -8], [r, 0], [0, 0]] }],
});
const items = Array.from({ length: 10 }, (_, i) => ({ id: `i${i}`, hardware: { shape: shape(i + 1) } as HardwareOut }));

function action(id: string, places: GuidePlace[], moves: FlatAction["action"]["moves"] = []): FlatAction {
  const step = { id: "s", title: "" };
  return { action: { id, text: "", adds: [], moves, places }, section: step, step, index: 0, inStep: 0 };
}

const place = (id: string, item: string, n: number): GuidePlace => ({
  id,
  item,
  axis: [0, 0, 1],
  at: Array.from({ length: n }, (_, i) => [i, 0, 0]),
});

function stage(actions: FlatAction[], index: number): StagePlace[] {
  const kit = drawnKit(items);
  const shown = withSlides(actions, kit);
  const frame = actionFrame([], shown, index);
  return shown.flatMap((a) => a.action.places ?? []).map((p) => ({ place: p, hardware: kit.get(p.item)!, motions: frame.get(p.id)! }));
}

describe("places", () => {
  it("slides a place in at its own action, never before, and lists what has no shape without drawing it", () => {
    const actions = [action("a", []), action("b", [place("p", "i0", 2), place("q", "none", 1)])];
    const kit = drawnKit(items);
    const shown = withSlides(actions, kit);
    expect(shown[1].action.places!.map((p) => p.id)).toEqual(["p"]);
    expect(actionFrame([], shown, 0).get("p")![0].phase).toBe("hidden");
    expect(actionFrame([], shown, 1).get("p")![0]).toEqual({ phase: "new", path: [[0, 0, 15], [0, 0, 0]] });
    expect(actionDuration(actionFrame([], shown, 1))).toBeGreaterThan(0);
  });

  it("moves only the named pieces of a place in a later action", () => {
    const moves = [{ component: "p", placements: [1], path: [[0, 0, 0], [0, 0, -4]] as [number, number, number][] }];
    const batches = batchPieces(stage([action("a", [place("p", "i0", 3)]), action("b", [], moves)], 1), new Set());
    expect(batches.map((b) => [b.path !== null, b.pieces.map((p) => p.index)])).toEqual([
      [false, [0, 2]],
      [true, [1]],
    ]);
  });

  it("draws 5000 pieces of 10 shapes in at most 20 calls at rest", () => {
    const places = items.map((item, i) => place(`p${i}`, item.id, 500));
    const actions = [action("a", places.slice(0, 5)), action("b", places.slice(5)), action("c", [])];
    expect(batchPieces(stage(actions, 2), new Set()).length).toBeLessThanOrEqual(20);
    // In their own action each place is one batch moved by one matrix.
    expect(batchPieces(stage(actions, 1), new Set())).toHaveLength(10);
  });

  it("boxes the pieces with where they start", () => {
    const [box] = pieceBoxes(stage([action("a", [place("p", "i0", 1)])], 0));
    expect(box).toEqual({ min: [-1, -1, 7], max: [1, 1, 15] });
  });
});

function measure(geometry: THREE.BufferGeometry) {
  const p = geometry.getAttribute("position");
  const [a, b, c] = [new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3()];
  let volume = 0;
  for (let i = 0; i < p.count; i += 3) {
    a.fromBufferAttribute(p, i);
    b.fromBufferAttribute(p, i + 1);
    c.fromBufferAttribute(p, i + 2);
    volume += a.dot(b.cross(c)) / 6;
  }
  geometry.computeBoundingBox();
  const { min, max } = geometry.boundingBox!;
  return { volume: Math.abs(volume), box: [min.toArray(), max.toArray()] };
}

describe("meshes", () => {
  it("match the pictures' within 1 %", () => {
    for (const row of snapshot as unknown as { name: string; shape: HardwareShape; box: number[][]; volume: number }[]) {
      const found = measure(shapeGeometry(row.shape)!);
      expect(Math.abs(found.volume / row.volume - 1), row.name).toBeLessThan(0.01);
      row.box.flat().forEach((v, i) => expect(found.box.flat()[i], row.name).toBeCloseTo(v, 1));
    }
  });

  it("turns +z onto the axis as the pictures do", () => {
    const x = (q: THREE.Quaternion) => new THREE.Vector3(1, 0, 0).applyQuaternion(q).toArray().map((v) => Math.round(v) + 0);
    expect(x(pieceRotation([0, 0, -1]))).toEqual([-1, 0, 0]);
    expect(x(pieceRotation([0, 0, 1], 90))).toEqual([0, 1, 0]);
    expect(x(pieceRotation([1, 0, 0]))).toEqual([0, 0, -1]);
  });

  it("poses a file: rotation * (unit * p) + seat", () => {
    const scene = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1));
    const { box } = measure(cadGeometry(scene, { unit: "inch", rotation: [0, 0, 0, 1], seat: [0, 0, 10] }));
    expect(box).toEqual([
      [expect.closeTo(-12.7, 3), expect.closeTo(-12.7, 3), expect.closeTo(-2.7, 3)],
      [expect.closeTo(12.7, 3), expect.closeTo(12.7, 3), expect.closeTo(22.7, 3)],
    ]);
  });
});

it("turns a thread the right-hand way as it goes in, and not at rest", () => {
  const path: [number, number, number][] = [[0, 0, 30], [0, 0, 0]];
  const at = (z: number) => turnAt(path, [0, 0, 1], [0, 0, z]);
  // Seen from where it comes from, clockwise: the angle about the way out falls.
  expect(at(30)).toBeCloseTo(6 * Math.PI);
  expect(at(15)).toBeCloseTo(3 * Math.PI);
  expect(at(0)).toBe(0);
  // Sideways movement turns nothing.
  expect(turnAt([[20, 0, 0], [0, 0, 0]], [0, 0, 1], [20, 0, 0])).toBe(0);
  const item = (id: string, category: string) =>
    ({ id, hardware: { category, shape: { length: 1, tone: "steel", solids: [] } } }) as never;
  const kit = drawnKit([item("s", "screw"), item("n", "nut"), item("i", "insert"), item("w", "washer"), item("m", "magnet"), item("p", "pin")]);
  expect([...kit.values()].map((h) => h.spins)).toEqual([true, true, false, false, false, false]);
});

describe("how far a place slides in", () => {
  const cad = (length: number) => ({ state: "ready", mesh_url: "/m.glb", pose: { unit: "mm", rotation: [0, 0, 0, 1], seat: [0, 0, 0] }, length });
  const from = (hardware: object) => {
    const kit = drawnKit([{ id: "x", hardware: hardware as HardwareOut }]);
    const [shown] = withSlides([action("a", [place("p", "x", 1)])], kit);
    return shown!.action.places![0]!.path![0]![2];
  };

  it("is 1.5 x the length of what is drawn, as in the server's pictures", () => {
    expect(from({ cad: cad(40) })).toBe(60);
    expect(from({ cad: cad(20), shape: shape(2) })).toBe(30);
    expect(from({ cad: cad(4) })).toBe(15);
    expect(from({ shape: shape(2) })).toBe(15);
  });
});

it("marks named pieces, and new ones only while none is named", () => {
  expect([isMarked("selected", true), isMarked("new", false), isMarked("new", true), isMarked("fitted", false)]).toEqual([true, true, false, false]);
});

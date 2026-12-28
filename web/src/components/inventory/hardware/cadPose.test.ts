import * as THREE from "three";
import { describe, expect, it } from "vitest";

import { DIRECTIONS, flipped, pointUp, seatFor, turned, upOf } from "./cadPose";

describe("cadPose", () => {
  it("points each of the six axes out of the hole, and keeps it when turned", () => {
    for (const d of DIRECTIONS) {
      expect(upOf(pointUp(d))).toBe(d);
      expect(upOf(turned(pointUp(d)))).toBe(d);
    }
    expect(upOf(flipped(pointUp("+z")))).toBe("-z");
  });

  it("centres the turned file on the axis and seats its end on the shape's", () => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(2, 4, 6));
    mesh.position.set(10, 0, 3);
    const shape = { length: 8, tone: "steel" as const, solids: [{ kind: "box" as const, size: [1, 1, 8] as [number, number, number], z: -4 }] };
    expect(seatFor(mesh, { unit: "mm", rotation: pointUp("+z"), seat: [0, 0, 0] }, shape)).toEqual([-10, 0, -8]);
    expect(seatFor(mesh, { unit: "inch", rotation: pointUp("+x"), seat: [0, 0, 0] }, null)[2]).toBe(-228.6);
  });
});

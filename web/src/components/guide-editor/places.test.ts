import { describe, expect, it } from "vitest";

import type { AssemblyHole } from "@/api/types";
import { addSection, addStep, duplicateStep, EMPTY_DRAFT, emptyAction, emptyStep, removeEntry } from "./draft";
import { addPieces, holeSeat, likeHoles, placedIn, removePlace } from "./places";

const step = { ...emptyStep("s", "S"), actions: [emptyAction("a")] };
const base = addStep(addSection({ ...EMPTY_DRAFT, items: [{ id: "i", name: "screw", quantity: 1 }] }, "x", "X"), "x", step);
const up = { at: [0, 0, 0] as [number, number, number], axis: [0, 0, 1] as [number, number, number] };
const hole: AssemblyHole = { component: "c", placement: 0, at: [0, 0, 5], axis: [0, 0, 1], d: 3, depth: 4, through: true };

describe("places", () => {
  it("joins pieces of one axis in a place and starts another for another axis", () => {
    const draft = addPieces(base, step, "a", "i", [up, { ...up, at: [5, 0, 0] }, { ...up, axis: [1, 0, 0] }]);
    const places = draft.steps.s.actions[0].places!;
    expect(places.map((p) => p.at.length)).toEqual([2, 1]);
    expect(placedIn(draft.steps.s, "i")).toBe(3);
    expect(removePlace(draft, step, "a", places[0].id).steps.s.actions[0].places).toHaveLength(1);
    expect(removeEntry(draft, "items", "i").steps.s.actions[0].places).toEqual([]);
    const copy = duplicateStep(draft, step, "t").steps.t.actions[0].places!;
    expect(copy[0].id).not.toBe(places[0].id);
  });

  it("seats at the clicked mouth or the far end, sunk by the depth", () => {
    expect(holeSeat(hole, false, 1)).toEqual({ at: [0, 0, 4], axis: [0, 0, 1] });
    expect(holeSeat(hole, true, 1)).toEqual({ at: [0, 0, 2], axis: [0, 0, -1] });
  });

  it("finds the holes alike: size, facing and plane", () => {
    const others = [{ ...hole, at: [9, 0, 5] }, { ...hole, d: 4 }, { ...hole, at: [0, 0, 9] }, { ...hole, axis: [0, 0, -1] }];
    expect(likeHoles([hole, ...(others as AssemblyHole[])], hole)).toHaveLength(2);
  });
});

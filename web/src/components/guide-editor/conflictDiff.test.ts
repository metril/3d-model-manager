import type { TFunction } from "i18next";
import { describe, expect, it } from "vitest";

import type { GuideStep } from "@/api/types";
import { action } from "@/components/viewer/guide/fixtures.test-util";
import { guideRows, stepRows, type Names } from "./conflictDiff";

const t = ((key: string, options?: Record<string, unknown>) =>
  options ? `${key} ${Object.values(options).join()}` : key) as unknown as TFunction;
const who: Names = { part: (id) => id, item: (id) => id, component: (id) => id };
const names = { mine: who, theirs: who };
const step = (over: Partial<GuideStep> = {}): GuideStep => ({
  id: "s",
  title: "Fit",
  warnings: [],
  photos: [],
  hardware: [],
  parts: [],
  actions: [action("a1", { text: "Push" })],
  ...over,
});
const lines = (rows: ReturnType<typeof stepRows>) => rows.map((r) => [r.key, r.mine, r.theirs]);

describe("stepRows", () => {
  it("lists only what differs", () => {
    const mine = step({ minutes: 5, parts: [{ part: "p", quantity: 2 }] });
    const theirs = step({ text: null, title: "Fit it", actions: [action("a1", { text: "Pull" }), action("a2", { text: "Turn" })] });
    expect(lines(stepRows(mine, theirs, undefined, names, t))).toEqual([
      ["title", "Fit", "Fit it"],
      ["time", "5 min", "—"],
      ["parts", "p × 2", "—"],
      ["a1", "Push", "Pull"],
      ["a2", "—", "Turn"],
    ]);
    // What the server writes as null is no difference.
    expect(stepRows(step(), step({ text: null, minutes: null }), undefined, names, t)).toEqual([]);
  });

  it("shows places that differ, also when only a spot does", () => {
    const placed = (x: number) =>
      step({ actions: [action("a1", { text: "Push", places: [{ id: "p", item: "screw", at: [[x, 0, 0]], axis: [0, 0, 1] }] })] });
    const line = (spot: string) => `guideEditor.diff.places screw × 1 · ${spot}`;
    expect(lines(stepRows(placed(0), placed(5), undefined, names, t))).toEqual([["a1", line("0 0 0"), line("5 0 0")]]);
    expect(lines(stepRows(placed(0), step(), undefined, names, t))).toEqual([["a1", line("0 0 0"), "—"]]);
    expect(stepRows(placed(0), placed(0), undefined, names, t)).toEqual([]);
  });

  it("shows what the other side changed to a deleted step", () => {
    const rows = stepRows(null, step({ title: "New" }), step(), names, t);
    expect(lines(rows)).toEqual([["title", "guideEditor.diff.deleted", "New"]]);
    expect(lines(stepRows(step(), null, undefined, names, t))[0]).toEqual(["title", "Fit", "guideEditor.diff.deleted"]);
  });
});

it("counts two whole guides", () => {
  const empty = { sections: [], steps: [], parts: [], items: [], tools: [], notes: [] };
  expect(lines(guideRows({ ...empty, steps: ["A", "B"] }, empty, t))).toEqual([["steps", "2\nA\nB", "—"]]);
});

import { expect, it } from "vitest";

import { partComponents, stepsUsing } from "./guideParts";
import { action, guide } from "@/components/viewer/guide/fixtures.test-util";

const components = [
  { id: "lid", ref: { path: "a.3mf", part: "1" } },
  { id: "base", ref: { path: "a.3mf", part: "2" } },
  { id: "clip", ref: { path: "clip.stl", part: null } },
];

it("finds a part's components and the steps using it", () => {
  const doc = guide([action("a", { adds: [{ component: "lid" }] })], [action("b")]);
  const part = { id: "p", name: "Lid", ref: { path: "a.3mf", part: "1" }, quantity: 1 };
  expect(partComponents(part, components)).toEqual(["lid"]);
  expect(partComponents({ ...part, ref: { path: "clip.stl" } }, components)).toEqual(["clip"]);
  expect(stepsUsing(doc, part, components).map((s) => s.id)).toEqual(["step0"]);
  doc.sections[0].steps[1].parts = [{ part: "p", quantity: 1 }];
  expect(stepsUsing(doc, part, components).map((s) => s.id)).toEqual(["step0", "step1"]);
});

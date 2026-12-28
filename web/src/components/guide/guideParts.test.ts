import { expect, it } from "vitest";

import { showInScroller, partComponents, stepsUsing } from "./guideParts";

const components = [
  { id: "lid", ref: { path: "a.3mf", part: "1" } },
  { id: "base", ref: { path: "a.3mf", part: "2" } },
  { id: "clip", ref: { path: "clip.stl", part: null } },
];

it("finds a part's components and the steps using it", () => {
  const step = (id: string, components: Record<string, null>) => ({
    id,
    title: id,
    version: 1,
    action_count: 1,
    actions: [`${id}a`],
    parts: [] as { part: string; quantity: number }[],
    hardware: [],
    photos: [],
    components,
  });
  const doc = { sections: [{ id: "s", title: "S", steps: [step("step0", { lid: null }), step("step1", {})] }] };
  const part = { id: "p", name: "Lid", ref: { path: "a.3mf", part: "1" }, quantity: 1 };
  expect(partComponents(part, components)).toEqual(["lid"]);
  expect(partComponents({ ...part, ref: { path: "clip.stl" } }, components)).toEqual(["clip"]);
  expect(stepsUsing(doc, part, components).map((s) => s.id)).toEqual(["step0"]);
  doc.sections[0].steps[1].parts = [{ part: "p", quantity: 1 }];
  expect(stepsUsing(doc, part, components).map((s) => s.id)).toEqual(["step0", "step1"]);
});

it("scrolls a row within its panel only, never the page", () => {
  const box = (tag: string, parent: HTMLElement) => {
    const el = parent.appendChild(document.createElement(tag));
    el.style.overflowY = "auto";
    Object.defineProperties(el, { scrollHeight: { value: 500 }, clientHeight: { value: 100 } });
    el.getBoundingClientRect = () => ({ top: 0, bottom: 100 }) as DOMRect;
    return el;
  };
  const row = (parent: HTMLElement) => {
    const el = parent.appendChild(document.createElement("div"));
    el.getBoundingClientRect = () => ({ top: 130, bottom: 150 }) as DOMRect;
    return el;
  };
  const page = box("main", document.body);
  showInScroller(row(page));
  expect(page.scrollTop).toBe(0);
  const panel = box("div", page);
  showInScroller(row(panel));
  expect([panel.scrollTop, page.scrollTop]).toEqual([50, 0]);
  page.remove();
});

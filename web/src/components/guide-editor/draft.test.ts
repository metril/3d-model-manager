import { describe, expect, it } from "vitest";

import type { GuideOut, HardwareOut } from "@/api/types";
import { action, guide } from "@/components/viewer/guide/fixtures.test-util";
import { applyCount, draftProblems, draftWarnings } from "./checks";
import {
  addStep,
  duplicateStep,
  emptyStep,
  fillFromAssembly,
  fromGuide,
  historyReducer,
  moveAction,
  moveSection,
  moveStep,
  newHistory,
  newId,
  removeEntry,
  removeStep,
  stepsOf,
  toGuideIn,
  updateAction,
  type Draft,
  type HistoryAction,
} from "./draft";
import { defaultPath, moveStart, readSimple, setSimple, startAxis } from "./paths";

const hardware = { id: 7, name: "Screw, socket head, M3 x 8" } as HardwareOut;

function saved(): GuideOut {
  const out = guide([action("a1", { camera: { direction: [0, 0, 1] } })], [action("a2")]);
  out.sections.push({ id: "t", title: "T", steps: [] });
  out.sections[0].steps[0].hardware = [{ item: "i1", quantity: 4, where: "rails" }];
  out.sections[0].steps[0].parts = [{ part: "p1", quantity: 1 }];
  out.sections[0].steps[0].text = "Hi";
  out.notes = [{ id: "n", title: "N", text: "" }];
  out.tools = [{ id: "t1", name: "Driver", used_for: null }];
  out.parts = [{ id: "p1", name: "rail", ref: { path: "rail.stl", part: null }, quantity: 1, status: "changed", file_id: 3 }];
  out.items = [
    { id: "i1", hardware_id: 7, name: hardware.name, quantity: 3, hardware, unit_cost: 0.1 },
    { id: "i2", name: "Pi", quantity: 1, hardware: null },
  ];
  return out;
}

const ids = (draft: Draft) => draft.sections.map((s) => s.steps.map((x) => x.id));
const components = [
  { id: "c1", name: "rail", ref: { path: "rail.stl", part: null }, placements: [{}, {}] },
  { id: "c2", name: "cover", ref: { path: "cover.stl", part: null } },
];

describe("conversion", () => {
  it("loses nothing on the way to GuideIn", () => {
    const out = saved();
    const body = toGuideIn(fromGuide(out));
    expect(body).toEqual({
      notes: out.notes,
      parts: [{ id: "p1", name: "rail", ref: { path: "rail.stl", part: null }, quantity: 1 }],
      items: [
        { id: "i1", hardware_id: 7, name: null, quantity: 3, unit_cost: 0.1 },
        { id: "i2", name: "Pi", quantity: 1 },
      ],
      tools: out.tools,
      sections: out.sections,
    });
  });

  it("keeps a name of one's own, and drops empty warnings", () => {
    const out = saved();
    out.items[0].name = "Rail screw";
    out.sections[0].steps[0].warnings = ["Careful", "  "];
    const body = toGuideIn(fromGuide(out));
    expect(body.items[0].name).toBe("Rail screw");
    expect(body.sections[0].steps[0].warnings).toEqual(["Careful"]);
  });
});

describe("edits", () => {
  it("moves steps within and across sections", () => {
    let draft = fromGuide(saved());
    draft = moveStep(draft, "step1", "s", 0);
    expect(ids(draft)).toEqual([["step1", "step0"], []]);
    draft = moveStep(draft, "step0", "t", 5);
    expect(ids(draft)).toEqual([["step1"], ["step0"]]);
    expect(moveStep(draft, "gone", "t", 0)).toBe(draft);
    expect(moveSection(draft, "t", -1).sections[0].id).toBe("t");
    expect(moveSection(draft, "s", -1).sections[0].id).toBe("s");
  });

  it("adds, duplicates and removes with ids that fit and never collide", () => {
    let draft = fromGuide(saved());
    const made = new Set<string>();
    for (let i = 0; i < 200; i++) made.add(newId(draft, "action"));
    expect(made.size).toBe(200);
    for (const id of made) expect(id).toMatch(/^[a-z0-9][a-z0-9_-]{0,63}$/);
    draft = addStep(draft, "t", emptyStep("new", "New"));
    draft = duplicateStep(draft, "step0", "copy");
    const actions = stepsOf(draft).flatMap((s) => s.actions.map((a) => a.id));
    expect(new Set(actions).size).toBe(actions.length);
    expect(ids(removeStep(draft, "copy"))).toEqual([["step0", "step1"], ["new"]]);
  });

  it("removes a part or item from the steps too", () => {
    let draft = removeEntry(fromGuide(saved()), "items", "i1");
    draft = removeEntry(draft, "parts", "p1");
    expect(stepsOf(draft)[0]).toMatchObject({ hardware: [], parts: [] });
    expect(draft.items.map((i) => i.id)).toEqual(["i2"]);
  });

  it("edits and reorders actions", () => {
    let draft = fromGuide(guide([action("a1"), action("a2")]));
    draft = moveAction(draft, "step0", "a2", 0);
    draft = updateAction(draft, "a1", (a) => ({ ...a, text: "x" }));
    expect(stepsOf(draft)[0].actions.map((a) => a.text)).toEqual(["a2", "x"]);
  });

  it("fills the missing printed parts and leaves quantities", () => {
    const draft = fromGuide(saved());
    const filled = fillFromAssembly(draft, components);
    expect(filled.added).toBe(1);
    expect(filled.draft.parts.map((p) => [p.name, p.quantity])).toEqual([["rail", 1], ["cover", 1]]);
    expect(fillFromAssembly(filled.draft, components).draft).toBe(filled.draft);
  });
});

describe("history", () => {
  const rename = (title: string, merge?: string): HistoryAction => ({
    type: "edit",
    merge,
    change: (d) => ({ ...d, notes: [{ id: "n", title, text: "" }] }),
  });
  const run = (...actions: HistoryAction[]) => actions.reduce(historyReducer, newHistory(fromGuide(null)));

  it("undoes and redoes", () => {
    const state = run(rename("a"), rename("b"), { type: "undo" });
    expect(state.present.notes[0].title).toBe("a");
    expect(historyReducer(state, { type: "redo" }).present.notes[0].title).toBe("b");
    expect(historyReducer(state, rename("c")).future).toEqual([]);
    const start = run();
    expect(historyReducer(start, { type: "undo" })).toBe(start);
    // Back at the start it is the same draft again, so nothing is unsaved.
    expect(run(rename("a"), { type: "undo" }).present).toEqual(start.present);
  });

  it("joins edits with one key until committed", () => {
    expect(run(rename("a", "k"), rename("ab", "k")).past).toHaveLength(1);
    expect(run(rename("a", "k"), { type: "commit" }, rename("ab", "k")).past).toHaveLength(2);
    expect(run(rename("a", "k"), rename("b", "j")).past).toHaveLength(2);
  });
});

describe("paths", () => {
  it("reads and writes direction and distance, keeping the rest point", () => {
    expect(readSimple(defaultPath())).toEqual({ direction: "down", distance: 60 });
    expect(readSimple([[4, 0, 0], [0, 0, 0]])).toEqual({ direction: "left", distance: 4 });
    expect(setSimple([[4, 0, 0], [0, 0, 5]], "up", 10)).toEqual([[0, 0, -5], [0, 0, 5]]);
  });

  it("refuses what the simple control can't show", () => {
    expect(readSimple([[1, 0, 1], [0, 0, 0]])).toBeNull();
    expect(readSimple([[0, 0, 1], [0, 0, 0], [0, 0, 0]])).toBeNull();
  });

  it("moves only the start", () => {
    expect(moveStart([[0, 0, 60], [0, 0, 0]], [0, 0, 1.3])).toEqual([[0, 0, 61.5], [0, 0, 0]]);
    expect(startAxis([[4, 0, 60], [4, 0, 0], [0, 0, 0]])).toEqual([0, 0, 1]);
    expect(startAxis(undefined)).toEqual([0, 0, 1]);
  });
});

describe("checks", () => {
  it("counts for the draft, with the number to use", () => {
    const out = saved();
    const draft = fromGuide(out);
    const warnings = draftWarnings(draft, components, new Set(), out);
    expect(warnings.map((w) => w.code)).toEqual(["file_changed", "part_count", "item_count", "item_unused", "component_unused", "component_unused"]);
    const fixed = warnings.reduce(applyCount, draft);
    expect(fixed.parts[0].quantity).toBe(2);
    expect(fixed.items[0].quantity).toBe(4);
  });

  it("names what a save would refuse", () => {
    const draft = fromGuide(guide([action("a1", { text: " " })]));
    expect(draftProblems(draft)).toEqual([{ code: "actionText", where: { section: "s", step: "step0", action: "a1" } }]);
  });
});

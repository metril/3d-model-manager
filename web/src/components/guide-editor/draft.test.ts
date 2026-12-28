import { describe, expect, it } from "vitest";

import type { GuideOperation, GuideOutline, GuideStep, HardwareOut } from "@/api/types";
import { action } from "@/components/viewer/guide/fixtures.test-util";
import { applyCount, countWarnings, draftProblems } from "./checks";
import {
  EMPTY_DRAFT,
  addStep,
  duplicateStep,
  emptyStep,
  fillFromAssembly,
  fromOutline,
  historyReducer,
  moveAction,
  moveSection,
  moveStep,
  newHistory,
  newId,
  removeEntry,
  removeSection,
  removeStep,
  summaries,
  summaryOf,
  updateAction,
  updateStep,
  viewOf,
  type Draft,
  type HistoryAction,
  addSection,
} from "./draft";
import { applied, buildOps, carryOver, carrySaved, conflicts, rebase, stepsToRewrite } from "./patch";
import { defaultPath, moveStart, readSimple, setSimple, startAxis } from "./paths";

const hardware = { id: 7, name: "Screw, socket head, M3 x 8" } as HardwareOut;
const step = (id: string, over: Partial<GuideStep> = {}): GuideStep => ({ ...emptyStep(id, id), ...over });

const first = step("s0", { actions: [action("a1")], hardware: [{ item: "i1", quantity: 4 }], parts: [{ part: "p1", quantity: 1 }] });

function saved(sections: Record<string, string[]> = { s: ["s0", "s1", "s2"], t: [] }): GuideOutline {
  return {
    version: 1,
    revision_id: 1,
    can_edit: true,
    warning_count: 0,
    notes: [{ id: "n", title: "N", text: "" }],
    tools: [],
    parts: [{ id: "p1", name: "rail", ref: { path: "rail.stl", part: null }, quantity: 1, status: "ok", file_id: 3 }],
    items: [
      { id: "i1", hardware_id: 7, name: hardware.name, quantity: 3, hardware },
      { id: "i2", name: "Pi", quantity: 1, hardware: null },
    ],
    sections: Object.entries(sections).map(([id, steps]) => ({
      id,
      title: id,
      steps: steps.map((x) => ({ ...summaryOf(x === "s0" ? first : step(x)), version: 1 })),
    })),
  };
}

const ids = (draft: Draft) => draft.sections.map((s) => s.steps);
const components = [
  { id: "c1", name: "rail", ref: { path: "rail.stl", part: null }, placements: [{}, {}] },
  { id: "c2", name: "cover", ref: { path: "cover.stl", part: null } },
];

/** The server's side of the operations on order. */
function order(start: Draft, ops: GuideOperation[]) {
  let sections = start.sections.map((s) => ({ ...s, steps: [...s.steps] }));
  const find = (id: string) => sections.find((s) => s.id === id)!;
  const drop = (step: string) => sections.forEach((s) => (s.steps = s.steps.filter((x) => x !== step)));
  const place = <T,>(list: T[], value: T, position?: number | null) => {
    expect(position ?? list.length).toBeLessThanOrEqual(list.length);
    list.splice(position ?? list.length, 0, value);
  };
  for (const op of ops) {
    if (op.op === "put_section") {
      const found = sections.find((s) => s.id === op.section.id);
      if (found) found.title = op.section.title;
      else place(sections, { ...op.section, steps: [] }, op.position);
    } else if (op.op === "move_section") {
      const moving = find(op.section);
      sections = sections.filter((s) => s !== moving);
      place(sections, moving, op.position);
    } else if (op.op === "delete_section") {
      expect(find(op.section).steps).toEqual([]);
      sections = sections.filter((s) => s.id !== op.section);
    } else if (op.op === "delete_step") drop(op.step);
    else if (op.op === "move_step") {
      drop(op.step);
      place(find(op.section).steps, op.step, op.position);
    } else if (op.op === "put_step") {
      const home = sections.find((s) => s.steps.includes(op.step.id));
      if (home) expect(home.id).toBe(op.section);
      else place(find(op.section).steps, op.step.id, op.position);
    }
  }
  return sections;
}

describe("draft", () => {
  it("holds no content until a step is changed, and sends only that", () => {
    const base = fromOutline(saved());
    expect(base.steps).toEqual({});
    expect(base.items[0].name).toBeNull();
    expect(buildOps(base, base)).toEqual([]);
    const draft = updateStep(base, step("s1"), (s) => ({ ...s, title: "x", warnings: ["", "w"] }));
    expect(buildOps(base, draft)).toEqual([{ op: "put_step", section: "s", step: { ...step("s1"), title: "x", warnings: ["w"] } }]);
  });

  it("moves and deletes unopened steps by id", () => {
    const base = fromOutline(saved());
    expect(buildOps(base, moveStep(base, "s2", "t", 0))).toEqual([{ op: "move_step", step: "s2", section: "t", position: 0 }]);
    expect(buildOps(base, moveStep(base, "s0", "s", 2))).toEqual([{ op: "move_step", step: "s0", section: "s", position: 2 }]);
    expect(buildOps(base, removeStep(base, "s1"))).toEqual([{ op: "delete_step", step: "s1" }]);
    expect(buildOps(base, removeSection(base, "s")).map((o) => o.op)).toEqual([
      "delete_step",
      "delete_step",
      "delete_step",
      "delete_section",
    ]);
  });

  it("leaves the server with the draft's order after any edits", () => {
    let seed = 7;
    const random = (n: number) => (seed = (seed * 48271) % 2147483647) % n;
    const base = fromOutline(saved({ a: ["1", "2", "3", "4"], b: ["5", "6"], c: [], d: ["7", "8", "9"] }));
    for (let run = 0; run < 400; run++) {
      let draft = base;
      for (let n = 0; n < 1 + random(8); n++) {
        const all = ids(draft).flat();
        const section = draft.sections[random(draft.sections.length)]?.id;
        const one = all[random(all.length)];
        const kind = random(7);
        if (kind < 3 && one && section) draft = moveStep(draft, one, section, random(5));
        else if (kind === 3 && one) draft = removeStep(draft, one);
        else if (kind === 4 && section) draft = addStep(draft, section, step(newId(draft, "step")));
        else if (kind === 5 && section) draft = moveSection(draft, section, random(2) ? 1 : -1);
        else if (kind === 6 && section && random(2)) draft = removeSection(draft, section);
      }
      expect(order(base, buildOps(base, draft))).toEqual(draft.sections);
    }
  });

  it("removes a part or item from unopened steps at the save", () => {
    const base = fromOutline(saved());
    const draft = removeEntry(removeEntry(base, "items", "i1"), "parts", "p1");
    expect(stepsToRewrite(base, draft, saved())).toEqual(["s0"]);
    expect(viewOf(draft, summaries(saved())).byId.get("s0")).toMatchObject({ hardware: [], parts: [] });
    const put = buildOps(base, draft, [first]).find((o) => o.op === "put_step");
    expect(put).toMatchObject({ step: { id: "s0", hardware: [], parts: [] } });
  });

  it("keeps ids apart from those of unopened steps", () => {
    let draft = fromOutline(saved());
    expect(draft.reserved.has("a1")).toBe(true);
    const made = new Set<string>();
    for (let i = 0; i < 200; i++) made.add(newId(draft, "action"));
    expect(made.size).toBe(200);
    for (const id of made) expect(id).toMatch(/^[a-z0-9][a-z0-9_-]{0,63}$/);
    draft = duplicateStep(draft, first, "copy");
    expect(ids(draft)[0]).toEqual(["s0", "copy", "s1", "s2"]);
    expect(draft.steps.copy.actions[0].id).not.toBe("a1");
  });

  it("edits and reorders actions", () => {
    const two = step("s1", { actions: [action("a1"), action("a2")] });
    let draft = moveAction(fromOutline(saved()), two, "a2", 0);
    draft = updateAction(draft, two, "a1", (a) => ({ ...a, text: "x" }));
    expect(draft.steps.s1.actions.map((a) => a.text)).toEqual(["x", "a2"].reverse());
  });

  it("fills the missing printed parts and leaves quantities", () => {
    const draft = fromOutline(saved());
    const filled = fillFromAssembly(draft, components);
    expect(filled.added).toBe(1);
    expect(filled.draft.parts.map((p) => [p.name, p.quantity])).toEqual([["rail", 1], ["cover", 1]]);
    expect(fillFromAssembly(filled.draft, components).draft).toBe(filled.draft);
  });

  it("gives the outline a save leaves", () => {
    const base = fromOutline(saved());
    const draft = moveStep(updateStep(base, step("s1"), (s) => ({ ...s, title: "x" })), "s1", "t", 0);
    const out = applied(saved(), draft, {
      version: 2,
      revision_id: 1,
      removed: [],
      warnings: [],
      steps: [{ ...summaryOf(draft.steps.s1), version: 2, section: "t" }],
    }, true);
    expect(out.sections[1].steps).toEqual([{ ...summaryOf(draft.steps.s1), version: 2 }]);
    expect(out.sections[0].steps.map((s) => s.id)).toEqual(["s0", "s2"]);
  });
});

describe("another's save", () => {
  const theirs = (change: (o: GuideOutline) => void) => {
    const out = saved();
    out.version = 2;
    change(out);
    return out;
  };

  it("is taken silently when it touched none of my steps", () => {
    const draft = updateStep(fromOutline(saved()), step("s1"), (s) => ({ ...s, title: "mine" }));
    const other = theirs((o) => {
      o.sections[0].steps[2].version = 2;
      o.tools = [{ id: "t", name: "Driver" }];
    });
    expect(conflicts(saved(), draft, other)).toEqual([]);
    const out = rebase(saved(), draft, other);
    expect(out.draft.tools).toBe(out.base.tools);
    expect(buildOps(out.base, out.draft).map((o) => o.op)).toEqual(["put_step"]);
  });

  it("merges the lists by entry", () => {
    const draft = removeEntry(fromOutline(saved()), "items", "i2");
    const other = theirs((o) => (o.items = [...o.items, { id: "i3", name: "Fan", quantity: 1, hardware: null }]));
    expect(rebase(saved(), draft, other).draft.items.map((i) => i.id)).toEqual(["i1", "i3"]);
  });

  it("asks about steps changed on both sides, each way round", () => {
    let draft = updateStep(fromOutline(saved()), step("s1"), (s) => ({ ...s, title: "mine" }));
    draft = updateStep(draft, step("s2"), (s) => ({ ...s, title: "kept" }));
    draft = removeStep(draft, "s0");
    const other = theirs((o) => {
      o.sections[0].steps[0].version = 2;
      o.sections[0].steps[1].version = 2;
      o.sections[0].steps.splice(2, 1);
    });
    expect(conflicts(saved(), draft, other).map((c) => [c.id, c.mine, c.theirs])).toEqual([
      ["s0", "deleted", "edited"],
      ["s1", "edited", "edited"],
      ["s2", "edited", "deleted"],
    ]);
    const mine = rebase(saved(), draft, other, { s0: "mine", s1: "mine", s2: "mine" });
    expect(order(mine.base, buildOps(mine.base, mine.draft))[0].steps).toEqual(["s1", "s2"]);
    const given = rebase(saved(), draft, other, { s0: "theirs", s1: "theirs", s2: "theirs" });
    expect(given.draft).toBe(given.base);
  });

  it("brings back a section of mine they deleted", () => {
    const draft = addStep(fromOutline(saved()), "t", step("new"));
    const other = theirs((o) => o.sections.pop());
    const out = rebase(saved(), draft, other);
    expect(order(out.base, buildOps(out.base, out.draft)).map((s) => s.steps)).toEqual([["s0", "s1", "s2"], ["new"]]);
  });
});

describe("history", () => {
  const rename = (title: string, merge?: string): HistoryAction => ({
    type: "edit",
    merge,
    change: (d) => ({ ...d, notes: [{ id: "n", title, text: "" }] }),
  });
  const run = (...actions: HistoryAction[]) => actions.reduce(historyReducer, newHistory(EMPTY_DRAFT));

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

describe("history across saves", () => {
  const outline = saved();
  const from = { outline, draft: fromOutline(outline) };
  const s1 = step("s1");
  const sent = removeStep(updateStep(from.draft, s1, (s) => ({ ...s, title: "new" })), "s2");
  const written = { ...s1, title: "new" };
  const out = {
    version: outline.version + 1,
    revision_id: 1,
    removed: ["s2"],
    warnings: [],
    steps: [{ ...summaryOf(written), version: outline.version + 1, section: "s" }],
  };
  const next = { outline: applied(outline, sent, out, true), draft: fromOutline(applied(outline, sent, out, true)) };
  const before = new Map([["s1", s1], ["s2", step("s2")]]);
  const carry = (d: Draft) => carrySaved(d, sent, next.draft, before, new Map([["s1", written]]));

  it("undoes past a save as a normal change", () => {
    expect(carry(sent)).toBe(next.draft);
    const undone = carry(from.draft);
    expect(undone.steps).toEqual({ s1, s2: step("s2") });
    expect(buildOps(next.draft, undone)).toEqual([
      { op: "put_step", section: "s", step: s1 },
      { op: "put_step", section: "s", step: step("s2"), position: 2 },
    ]);
    // Redone, nothing is unsaved.
    expect(carry({ ...sent })).toBe(next.draft);
    const state = historyReducer({ past: [from.draft], present: sent, future: [], merge: null }, { type: "carry", map: carry });
    expect(state.present).toBe(next.draft);
    expect(state.past).toHaveLength(1);
  });

  it("drops only what someone else's version replaced", () => {
    const theirs = { ...outline, version: 9, sections: outline.sections.map((s) => ({ ...s, steps: s.steps.map((x) => (x.id === "s1" ? { ...x, version: 9 } : x)) })) };
    const to = { outline: theirs, draft: fromOutline(theirs) };
    const mine = updateStep(sent, step("s0"), (s) => ({ ...s, title: "also" }));
    const carried = carryOver(mine, from, to);
    expect(Object.keys(carried.steps)).toEqual(["s0"]);
    expect(carried.sections[0].steps).toEqual(["s0", "s1"]);
    expect(carryOver(mine, from, to, { s1: "mine" }).steps.s1.title).toBe("new");
    // A change to their step alone is no undo step any more.
    const edited = updateStep(from.draft, s1, (s) => ({ ...s, title: "new" }));
    expect(carryOver(edited, from, to)).toBe(to.draft);
  });
});

describe("a first guide someone else wrote meanwhile", () => {
  it("is one choice, and none when theirs is gone", () => {
    const draft = addSection(EMPTY_DRAFT, "new", "Mine");
    expect(conflicts(null, draft, saved())).toEqual([{ id: "", title: "", mine: "edited", theirs: "edited" }]);
    expect(conflicts(null, draft, null)).toEqual([]);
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
  it("counts from the summaries and the draft, with the number to use", () => {
    const base = fromOutline(saved());
    const counts = countWarnings(base, viewOf(base, summaries(saved())), components);
    expect(counts.map((w) => [w.code, w.used])).toEqual([["part_count", 2], ["item_count", 4]]);
    const fixed = counts.reduce(applyCount, base);
    expect([fixed.parts[0].quantity, fixed.items[0].quantity]).toEqual([2, 4]);
  });

  it("names what a save would refuse", () => {
    const draft = updateStep(fromOutline(saved()), step("s1"), (s) => ({ ...s, actions: [action("a9", { text: " " })] }));
    expect(draftProblems(draft)).toEqual([{ code: "actionText", where: { section: "s", step: "s1", action: "a9" } }]);
  });
});

it("keeps the direction of a part dragged to where it comes to rest", () => {
  const out = moveStart(defaultPath("left", 4), [-4, 0, 0]);
  expect(readSimple(out)).toEqual({ direction: "left", distance: 0.5 });
});

describe("removing a part that is placed and then moved", () => {
  const move = { component: "pl", placements: null, path: [[0, 0, 5], [0, 0, 0]] };
  const places = step("s0", {
    actions: [
      { ...action("a1"), places: [{ id: "pl", item: "i1", axis: [0, 0, 1], at: [[0, 0, 0]] }] },
      { ...action("a2"), moves: [move] },
    ],
  } as Partial<GuideStep>);
  const later = step("s1", { actions: [{ ...action("a3"), moves: [move] }] } as Partial<GuideStep>);
  const outline = () => {
    const out = saved();
    const [s0, s1] = out.sections[0]!.steps;
    s0!.placed = [{ item: "i1", count: 1 }];
    s1!.components = { pl: null };
    return out;
  };
  const put = (ops: ReturnType<typeof buildOps>, id: string) =>
    ops.flatMap((o) => (o.op === "put_step" && o.step.id === id ? o.step.actions : []));

  it("drops the later moves of its places, in unopened steps too", () => {
    const base = fromOutline(outline());
    const draft = removeEntry(base, "items", "i1");
    expect(stepsToRewrite(base, draft, outline())).toEqual(["s0", "s1"]);
    const ops = buildOps(base, draft, [places, later]);
    expect(put(ops, "s0").flatMap((a) => a.moves)).toEqual([]);
    expect(put(ops, "s1").map((a) => a.moves)).toEqual([[]]);
  });

  it("remembers the places taken out of an opened step", () => {
    const base = fromOutline(outline());
    const opened = updateStep(base, places, (s) => ({ ...s, title: "x" }));
    const draft = removeEntry(opened, "items", "i1");
    expect(draft.steps.s0!.actions.flatMap((a) => a.moves)).toEqual([]);
    expect(stepsToRewrite(base, draft, outline())).toEqual(["s1"]);
    expect(put(buildOps(base, draft, [later]), "s1").map((a) => a.moves)).toEqual([[]]);
  });
});

import { expect, it } from "vitest";

import type { GuideOutline, GuideStep } from "@/api/types";
import { goneFiles, withoutGone } from "./checks";
import { emptyStep, fromOutline, removeEntry, removeSection, summaryOf, updateStep, upsert } from "./draft";
import { carryOver, conflicts, rebase } from "./patch";

const step: GuideStep = { ...emptyStep("s0", "s0"), parts: [{ part: "p1", quantity: 1 }], hardware: [{ item: "i1", quantity: 2 }] };

const saved: GuideOutline = {
  version: 1,
  revision_id: 1,
  can_edit: true,
  warning_count: 0,
  notes: [
    { id: "n", title: "N", text: "old" },
    { id: "m", title: "M", text: "" },
  ],
  tools: [],
  parts: [{ id: "p1", name: "rail", ref: { path: "rail.stl", part: null }, quantity: 1, status: "ok", file_id: 3 }],
  items: [{ id: "i1", name: "Pi", quantity: 1, hardware: null }],
  sections: [{ id: "s", title: "s", steps: [{ ...summaryOf(step), version: 1 }] }],
};
const theirs = (change: (o: GuideOutline) => void) => {
  const out = structuredClone(saved);
  out.version = 2;
  change(out);
  return out;
};
const base = fromOutline(saved);

it("merges both sides' changes to one entry by field", () => {
  const draft = upsert(upsert(base, "notes", { id: "n", title: "Mine", text: "old" }), "parts", { ...base.parts[0], quantity: 4 });
  const other = theirs((o) => {
    o.notes[0].text = "theirs";
    o.parts[0].name = "Rail, long";
  });
  expect(conflicts(saved, draft, other)).toEqual([]);
  const { draft: out } = rebase(saved, draft, other);
  expect(out.notes[0]).toEqual({ id: "n", title: "Mine", text: "theirs" });
  expect(out.parts[0]).toMatchObject({ name: "Rail, long", quantity: 4 });
});

it("asks when both changed one field, or one side deleted what the other changed", () => {
  let draft = upsert(base, "notes", { id: "n", title: "N", text: "mine" });
  draft = removeEntry(draft, "notes", "m");
  draft = upsert(draft, "items", { ...base.items[0], quantity: 5 });
  draft = { ...draft, sections: [{ ...draft.sections[0], title: "Mine" }] };
  const other = theirs((o) => {
    o.notes[0].text = "theirs";
    o.notes[1].title = "M2";
    o.items = [];
    o.sections[0].title = "Theirs";
  });
  const list = conflicts(saved, draft, other);
  expect(list.map((c) => [c.id, c.mine, c.theirs])).toEqual([
    ["sections\ns", "edited", "edited"],
    ["notes\nn", "edited", "edited"],
    ["notes\nm", "deleted", "edited"],
    ["items\ni1", "edited", "deleted"],
  ]);
  const pick = (choice: "mine" | "theirs") =>
    rebase(saved, draft, other, Object.fromEntries(list.map((c) => [c.id, choice]))).draft;
  const mine = pick("mine");
  expect(mine.notes.map((n) => n.text)).toEqual(["mine"]);
  expect(mine.items[0].quantity).toBe(5);
  expect(mine.sections[0].title).toBe("Mine");
  const kept = pick("theirs");
  expect(kept.notes.map((n) => n.title)).toEqual(["N", "M2"]);
  expect(kept.notes[0].text).toBe("theirs");
  expect(kept.items).toEqual([]);
  expect(kept.sections[0].title).toBe("Theirs");
});

it("keeps my order when they changed an entry", () => {
  const draft = { ...base, notes: [base.notes[1], base.notes[0]] };
  const { draft: out } = rebase(saved, draft, theirs((o) => (o.notes[0].text = "theirs")));
  expect(out.notes.map((n) => [n.id, n.text])).toEqual([["m", ""], ["n", "theirs"]]);
});

it("brings back the entries a kept step uses, when they removed them or the whole guide", () => {
  const draft = updateStep(base, step, (s) => ({ ...s, title: "Mine" }));
  const removed = theirs((o) => {
    o.parts = [];
    o.items = [];
    o.sections[0].steps = [{ ...summaryOf(emptyStep("s0", "s0")), version: 2 }];
  });
  for (const other of [removed, null]) {
    const out = carryOver(draft, { outline: saved, draft: base }, { outline: other, draft: fromOutline(other) }, { s0: "mine" });
    expect(out.parts.map((p) => p.id)).toEqual(["p1"]);
    expect(out.items.map((i) => i.id)).toEqual(["i1"]);
    expect(out.steps.s0.hardware).toHaveLength(1);
  }
});

it("names the newly added files a version lacks, and saves without them", () => {
  const draft = updateStep(
    upsert(base, "parts", { id: "p2", name: "lid", ref: { path: "lid.stl", part: null }, quantity: 1 }),
    step,
    (s) => ({ ...s, photos: [{ path: "guide/a.jpg" }], parts: [...s.parts, { part: "p2", quantity: 1 }] }),
  );
  // rail.stl is gone too, but the saved guide already names it: the server takes it.
  const gone = goneFiles(saved, draft, []);
  expect(gone.map((g) => g.path)).toEqual(["lid.stl", "guide/a.jpg"]);
  const out = withoutGone(draft, gone);
  expect([out.parts.map((p) => p.id), out.steps.s0.photos, out.steps.s0.parts.map((p) => p.part)]).toEqual([["p1"], [], ["p1"]]);
});

it("asks before a deleted section takes the other side's title or new step with it", () => {
  const draft = removeSection(base, "s");
  const other = theirs((o) => {
    o.sections[0].title = "Theirs";
    o.sections[0].steps.push({ ...summaryOf(emptyStep("new", "new")), version: 1 });
  });
  const list = conflicts(saved, draft, other);
  expect(list.map((c) => [c.id, c.mine, c.theirs])).toEqual([["sections\ns", "deleted", "edited"]]);
  const pick = (choice: "mine" | "theirs") => rebase(saved, draft, other, { "sections\ns": choice }).draft.sections;
  expect(pick("mine")).toEqual([]);
  expect(pick("theirs")).toEqual([{ id: "s", title: "Theirs", steps: ["new"] }]);
  // Renamed only: the empty section stays when theirs is taken.
  const renamed = theirs((o) => (o.sections[0].title = "Theirs"));
  expect(rebase(saved, draft, renamed, { "sections\ns": "theirs" }).draft.sections).toEqual([
    { id: "s", title: "Theirs", steps: [] },
  ]);
  // The other way round: they deleted the section I renamed.
  const mine = { ...base, sections: [{ ...base.sections[0], title: "Mine" }] };
  const gone = theirs((o) => (o.sections = []));
  expect(conflicts(saved, mine, gone).map((c) => [c.id, c.mine, c.theirs])).toEqual([["sections\ns", "edited", "deleted"]]);
  expect(rebase(saved, mine, gone, { "sections\ns": "mine" }).draft.sections).toEqual([{ id: "s", title: "Mine", steps: [] }]);
  expect(rebase(saved, mine, gone, { "sections\ns": "theirs" }).draft.sections).toEqual([]);
});

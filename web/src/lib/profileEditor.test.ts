import { describe, expect, it } from "vitest";

import type { ProfileCompareRow, ProfileSetting } from "@/api/types";
import {
  buildPatch,
  currentValue,
  depsValue,
  editKey,
  emptyDraft,
  guessCurrentPrinter,
  initDeps,
  isLastLocked,
  onlyDifferences,
  pairUp,
  resetKey,
  textToValue,
  toggleAll,
  toggleItem,
  valueToText,
} from "@/lib/profileEditor";

const setting = (value: ProfileSetting["value"], parent: ProfileSetting["parent_value"], changed = value !== parent): ProfileSetting => ({
  value,
  parent_value: parent,
  inherited: !changed,
  changed,
  tab: "Filament",
  group: "G",
});

describe("dependencies", () => {
  it("empty list means all printers; save writes []", () => {
    const s = initDeps([]);
    expect(s.all).toBe(true);
    expect(depsValue(s)).toEqual([]);
    expect(depsValue(initDeps(["A"]))).toEqual(["A"]);
  });

  it("turning All on keeps the selection and turning it off restores it", () => {
    let s = initDeps(["A", "B"]);
    s = toggleAll(s, true);
    expect(depsValue(s)).toEqual([]);
    s = toggleAll(s, false, "Z");
    expect(s).toEqual({ all: false, selected: ["A", "B"] });
  });

  it("with nothing ever chosen, turning All off selects the current printer", () => {
    const s = toggleAll(initDeps([]), false, "A1 mini");
    expect(s.selected).toEqual(["A1 mini"]);
    expect(depsValue(s)).toEqual(["A1 mini"]);
  });

  it("ignores item toggles while All is on", () => {
    const s = initDeps(["A"]);
    const on = toggleAll(s, true);
    expect(toggleItem(on, "B")).toBe(on);
  });

  it("locks the last ticked printer but allows others", () => {
    let s = toggleAll(initDeps([]), false, "A");
    expect(isLastLocked(s, "A")).toBe(true);
    expect(toggleItem(s, "A").selected).toEqual(["A"]);
    s = toggleItem(s, "B");
    expect(isLastLocked(s, "A")).toBe(false);
    expect(toggleItem(s, "A").selected).toEqual(["B"]);
  });

  it("guesses the current printer from the Orca '@' suffix", () => {
    expect(guessCurrentPrinter("PLA @ P1", ["X", "P1"])).toBe("P1");
    expect(guessCurrentPrinter("PLA", ["X", "P1"])).toBe("X");
  });
});

describe("patch building", () => {
  const saved = setting(["220"], ["215"]);

  it("sets only keys that differ from the saved value", () => {
    let d = editKey(emptyDraft, "t", ["230"], saved);
    expect(buildPatch(d)).toEqual({ set: { t: ["230"] } });
    d = editKey(d, "t", ["220"], saved);
    expect(buildPatch(d)).toEqual({});
  });

  it("reset goes to the reset list and shows the parent value", () => {
    const d = resetKey(emptyDraft, "t", saved);
    expect(buildPatch(d)).toEqual({ reset: ["t"] });
    expect(currentValue("t", saved, d)).toEqual(["215"]);
  });

  it("editing after a reset cancels the reset; reset cancels an edit", () => {
    let d = resetKey(emptyDraft, "t", saved);
    d = editKey(d, "t", ["999"], saved);
    expect(buildPatch(d)).toEqual({ set: { t: ["999"] } });
    d = resetKey(d, "t", saved);
    expect(buildPatch(d)).toEqual({ reset: ["t"] });
  });

  it("resetting an unchanged key is a no-op", () => {
    expect(buildPatch(resetKey(emptyDraft, "t", setting("1", "1")))).toEqual({});
  });
});

describe("value text", () => {
  it("edits single-element arrays element-wise and keeps the shape", () => {
    expect(textToValue(["220"], "230")).toEqual(["230"]);
    expect(textToValue("1", "2")).toBe("2");
    expect(textToValue(3, "4")).toBe(4);
  });
  it("edits multi-element scalar arrays as a comma-joined field", () => {
    expect(valueToText(["1", "2"])).toBe("1, 2");
    expect(textToValue(["1", "2"], "3, 4")).toEqual(["3", "4"]);
  });
  it("is read-only for nested arrays", () => {
    // @ts-expect-error nested arrays are outside the declared type but can occur at runtime
    expect(textToValue([["a"]], "x")).toBeUndefined();
  });
});

describe("pairUp", () => {
  it("pairs first-layer and other-layer keys when both exist", () => {
    const r = pairUp(["nozzle_temperature_initial_layer", "nozzle_temperature", "lone_initial_layer", "x"]);
    expect(r.pairs).toEqual([["nozzle_temperature_initial_layer", "nozzle_temperature"]]);
    expect(r.rest).toEqual(["lone_initial_layer", "x"]);
  });
});

describe("only differences", () => {
  const row = (key: string, values: ProfileCompareRow["values"]): ProfileCompareRow => ({
    key,
    tab: "t",
    group: "g",
    values,
    all_equal: false,
  });
  const rows = [row("same", { 1: "a", 2: "a" }), row("diff", { 1: "a", 2: "b" }), row("absent", { 1: "a", 2: null })];

  it("keeps rows where another column differs from this profile", () => {
    const out = onlyDifferences(rows, 1, (r) => r.values[1] ?? null);
    expect(out.map((r) => r.key)).toEqual(["diff", "absent"]);
  });
  it("uses the edited (draft) value of this profile", () => {
    const out = onlyDifferences(rows, 1, (r) => (r.key === "diff" ? "b" : (r.values[1] ?? null)));
    expect(out.map((r) => r.key)).toEqual(["absent"]);
  });
});

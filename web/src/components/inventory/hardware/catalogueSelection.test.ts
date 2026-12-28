import { describe, expect, it } from "vitest";

import type { HardwareGroup } from "@/api/types";
import { groupState, NOTHING, partTicked, selected, tickGroups, toggleGroup, togglePart } from "./catalogueSelection";

const group: HardwareGroup = { category: "screw", kind: null, key: "socket|M3", variant: "socket", size: "M3", count: 4 };

describe("catalogue selection", () => {
  const other: HardwareGroup = { ...group, key: "socket|M4", size: "M4" };

  it("ticks every group at once, over what was ticked or taken out by hand", () => {
    let s = togglePart(toggleGroup(NOTHING, group, {}), 7, group, {});
    s = togglePart(s, 9, other, {});
    s = tickGroups(s, [group, other], {});
    expect(selected(s)).toMatchObject({ ids: [], exclude: [] });
    expect(groupState(s, group, {})).toBe(true);
    expect(groupState(toggleGroup(s, other, {}), other, {})).toBe(false);
  });

  it("adds a search's groups, keeping what another search left out", () => {
    let s = togglePart(toggleGroup(NOTHING, group, { q: "a" }), 7, group, { q: "a" });
    s = tickGroups(s, [group], { q: "b" });
    expect(selected(s)?.groups).toHaveLength(2);
    expect(selected(s)?.exclude).toEqual([7]);
    expect(selected(tickGroups(s, [other], { q: "b" }))?.groups).toHaveLength(3);
  });

  it("takes a whole group, and leaves out what is unticked in it", () => {
    let s = toggleGroup(NOTHING, group, {});
    expect(groupState(s, group, {})).toBe(true);
    expect(partTicked(s, 7, group, {})).toBe(true);
    s = togglePart(s, 7, group, {});
    expect(partTicked(s, 7, group, {})).toBe(false);
    expect(groupState(s, group, {})).toBe("indeterminate");
    expect(selected(s)).toEqual({ ids: [], groups: [{ category: "screw", key: "socket|M3" }], exclude: [7] });
    expect(selected(toggleGroup(s, group, {}))).toMatchObject({ exclude: [] });
  });

  it("keeps the search a group was ticked under", () => {
    const s = toggleGroup(NOTHING, group, { q: "m3", length_to: 8 });
    expect(selected(s)?.groups).toEqual([{ q: "m3", length_to: 8, category: "screw", key: "socket|M3" }]);
    expect(groupState(s, group, {})).toBe("indeterminate");
    expect(partTicked(s, 7, group, {})).toBe(false);
  });

  it("holds single parts, and unticking the group drops them", () => {
    const s = togglePart(NOTHING, 3, group, {});
    expect(selected(s)).toEqual({ ids: [3], groups: [], exclude: [] });
    expect(groupState(s, group, {})).toBe("indeterminate");
    expect(selected(togglePart(s, 3, group, {}))).toBeNull();
    expect(selected(toggleGroup(toggleGroup(s, group, {}), group, {}))).toBeNull();
  });

  it("is the same ticking whichever kind is chosen", () => {
    const s = toggleGroup(NOTHING, group, {});
    expect(groupState(s, group, { category: "screw" })).toBe(true);
    expect(partTicked(s, 7, group, { category: "screw", kind: "x" })).toBe(true);
    expect(selected(toggleGroup(s, group, { category: "screw" }))).toBeNull();
  });

  it("shows a group ticked whole as ticked under any search", () => {
    const s = toggleGroup(NOTHING, group, {});
    expect(groupState(s, group, { q: "m3" })).toBe(true);
    expect(partTicked(s, 7, group, { length_to: 8 })).toBe(true);
    expect(selected(togglePart(s, 7, group, { q: "m3" }))?.exclude).toEqual([7]);
  });

  it("keeps ticked parts and exclusions when ticked under a narrower search", () => {
    let s = togglePart(NOTHING, 3, group, {});
    s = toggleGroup(s, group, { length_to: 8 });
    expect(selected(s)?.ids).toEqual([3]);
    s = togglePart(toggleGroup(NOTHING, group, { q: "m3" }), 7, group, { q: "m3" });
    s = toggleGroup(s, group, { length_to: 8 });
    expect(selected(s)?.exclude).toEqual([7]);
    expect(selected(s)?.groups).toHaveLength(2);
    // ticked again where it already is: all of it goes
    expect(selected(toggleGroup(s, group, { length_to: 8 }))).toBeNull();
  });

  it("drops both when the whole group is ticked", () => {
    let s = togglePart(toggleGroup(NOTHING, group, { q: "m3" }), 7, group, { q: "m3" });
    s = togglePart(s, 9, { ...group }, {});
    s = toggleGroup(s, group, {});
    expect(selected(s)).toEqual({ ids: [], groups: [{ category: "screw", key: "socket|M3" }], exclude: [] });
  });
});

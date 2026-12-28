import { describe, expect, it } from "vitest";

import type { HardwareGroup } from "@/api/types";
import { groupState, NOTHING, partTicked, selected, toggleGroup, togglePart } from "./catalogueSelection";

const group: HardwareGroup = { category: "screw", kind: null, key: "socket|M3", variant: "socket", size: "M3", count: 4 };

describe("catalogue selection", () => {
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
});

import { describe, expect, it } from "vitest";

import { applyBody, initialSelection, pickedCount, setRows, setStatuses, setTake, statusesState } from "./selection";

const counts = { new: 100, changed: 10, same: 5, refused: 2 };

describe("what is ticked of an import", () => {
  it("starts with what adds something", () => {
    const s = initialSelection();
    expect(pickedCount(s, counts)).toBe(110);
    expect(statusesState(s, ["new", "changed", "same"], counts)).toBe("indeterminate");
    expect(applyBody(s)).toEqual({ status: ["new", "changed"], exclude: [] });
  });

  it("takes rows out of a whole status and adds rows outside it", () => {
    let s = setRows(initialSelection(), [{ n: 1, status: "new" }], false);
    s = setRows(s, [{ n: 2, status: "same" }, { n: 3, status: "refused" }], true);
    expect(pickedCount(s, counts)).toBe(110);
    expect(applyBody(s)).toEqual({ status: ["new", "changed"], exclude: [1], include: [2] });
  });

  it("sends only the rows when no status is ticked whole", () => {
    let s = setStatuses(initialSelection(), ["new", "changed", "same"], false);
    expect(pickedCount(s, counts)).toBe(0);
    s = setRows(s, [{ n: 7, status: "new" }], true);
    expect(applyBody(s)).toEqual({ rows: [7] });
  });

  it("ticks a row whose differences are taken, and forgets them when it is unticked", () => {
    const row = { n: 4, status: "changed" } as const;
    const s = setTake(setRows(initialSelection(), [row], false), row, true);
    expect(applyBody(s)).toMatchObject({ exclude: [], take: [4] });
    expect(applyBody(setRows(s, [row], false))).not.toHaveProperty("take");
    expect(applyBody({ ...s, takeAll: true })).toMatchObject({ take_all: true });
  });
});

import { describe, expect, it } from "vitest";

import { applyBody, initialSelection, isPicked, setRows, setStatuses, statusesState } from "./selection";

const counts = { new: 100, adds: 10, differs: 4, same: 5, refused: 2 };
const differs = { n: 2, status: "differs", differences: { notes: ["a", "b"] as [unknown, unknown] }, blocked: {} } as const;

describe("what is ticked of an import", () => {
  it("starts with what replaces nothing", () => {
    const s = initialSelection();
    expect(isPicked(s, { n: 1, status: "new" })).toBe(true);
    expect(isPicked(s, differs)).toBe(false);
    expect(isPicked(s, { n: 3, status: "same" })).toBe(false);
    expect(applyBody(s)).toEqual({ status: ["new", "adds"], exclude: [] });
  });

  it("takes the differences only of rows that were ticked and can be taken", () => {
    let s = setRows(initialSelection(), [{ n: 1, status: "new" }], false);
    s = setRows(s, [differs, { n: 3, status: "refused" }, { ...differs, n: 4, blocked: { notes: "not yours" } }], true);
    expect(applyBody(s)).toEqual({ status: ["new", "adds"], exclude: [1], take: [2] });
    expect(statusesState(s, ["differs"], counts)).toBe("indeterminate");
  });

  it("sends only the rows when no status is ticked whole", () => {
    let s = setStatuses(initialSelection(), ["new", "adds"], false);
    s = setRows(s, [{ n: 7, status: "new" }], true);
    expect(applyBody(s)).toEqual({ rows: [7], exclude: [] });
    expect(statusesState(s, ["new"], counts)).toBe("indeterminate");
  });

  it("ticks rows that would only give stock, while stock is asked for", () => {
    const row = { n: 9, status: "same", stocks: true } as const;
    expect(isPicked(initialSelection(), row)).toBe(false);
    const s = { ...initialSelection(), stock: true };
    expect(isPicked(s, row)).toBe(true);
    expect(applyBody(setRows(s, [row], false))).toMatchObject({ exclude: [9], stock: true });
  });
});

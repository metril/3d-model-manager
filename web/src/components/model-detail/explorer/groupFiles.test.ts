import { describe, expect, it } from "vitest";

import { groupFiles, stemOf } from "@/components/model-detail/explorer/groupFiles";
import { checkState } from "@/components/model-detail/explorer/selection";
import type { FileOut } from "@/api/types";

let id = 0;
function f(rel_path: string, format: string, kind = "mesh"): FileOut {
  return { id: ++id, rel_path, format, kind } as unknown as FileOut;
}

describe("stemOf", () => {
  it("strips one extension, or both for .gcode.3mf", () => {
    expect(stemOf("a/x.stl")).toBe("x");
    expect(stemOf("a/x.gcode.3mf")).toBe("x");
    expect(stemOf("x.GCODE.3MF")).toBe("x");
    expect(stemOf("v1.2.stl")).toBe("v1.2");
    expect(stemOf(".hidden")).toBe(".hidden");
  });
});

describe("groupFiles", () => {
  it("groups variants in one folder, ordered by format", () => {
    const items = groupFiles([f("x.gcode.3mf", "gcode_3mf", "sliced"), f("x.3mf", "3mf"), f("x.stl", "stl"), f("x.step", "step", "cad")]);
    expect(items).toHaveLength(1);
    const item = items[0];
    expect(item.type).toBe("group");
    if (item.type === "group") expect(item.group.files.map((file) => file.format)).toEqual(["step", "stl", "3mf", "gcode_3mf"]);
  });
  it("does not merge across folders and keeps singletons as files", () => {
    const items = groupFiles([f("a/x.stl", "stl"), f("b/x.3mf", "3mf"), f("y.stl", "stl")]);
    expect(items.every((item) => item.type === "file")).toBe(true);
  });
  it("never groups docs or images", () => {
    const items = groupFiles([f("r.md", "md", "doc"), f("r.pdf", "pdf", "doc")]);
    expect(items.every((item) => item.type === "file")).toBe(true);
  });
  it("groups stems case-insensitively, labelled by the first-ranked file", () => {
    const items = groupFiles([f("Part.STL", "stl"), f("part.3mf", "3mf")]);
    expect(items).toHaveLength(1);
    const item = items[0];
    if (item.type === "group") expect(item.group.stem).toBe("Part");
  });
  it("keeps first-occurrence order", () => {
    const items = groupFiles([f("a.stl", "stl"), f("b.stl", "stl"), f("a.3mf", "3mf")]);
    expect(items.map((item) => item.type)).toEqual(["group", "file"]);
  });
});

describe("checkState", () => {
  const sel = new Set(["a", "b"]);
  it("is tri-state", () => {
    expect(checkState(sel, ["a", "b"])).toBe(true);
    expect(checkState(sel, ["a", "c"])).toBe("indeterminate");
    expect(checkState(sel, ["c"])).toBe(false);
    expect(checkState(sel, [])).toBe(false);
  });
});

import { describe, expect, it } from "vitest";

import {
  collapseGroupsToVariant,
  groupFiles,
  otherOrcaVariants,
  pickGroupThumb,
  pickOrcaVariant,
  stemOf,
} from "@/components/model-detail/explorer/groupFiles";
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

describe("groupFiles repeat prints", () => {
  const print = (path: string, mtime: string | null = null) => ({ ...f(path, "gcode_3mf", "sliced"), mtime }) as FileOut;
  const first = (items: ReturnType<typeof groupFiles>) => {
    const item = items[0];
    if (item.type !== "group") throw new Error("expected group");
    return item.group;
  };
  it("joins x (2) prints to the group of x, newest first", () => {
    const older = print("d/x.gcode.3mf", "2026-01-01T00:00:00Z");
    const newer = print("d/x (2).gcode.3mf", "2026-02-01T00:00:00Z");
    const group = first(groupFiles([f("d/x.stl", "stl"), older, newer]));
    expect(group.stem).toBe("x");
    expect(group.files.map((file) => file.rel_path)).toEqual(["d/x.stl", "d/x (2).gcode.3mf", "d/x.gcode.3mf"]);
    // same result whatever the input order
    expect(first(groupFiles([newer, older, f("d/x.stl", "stl")])).files.map((file) => file.rel_path)).toEqual(group.files.map((file) => file.rel_path));
  });
  it("groups prints alone when there is no source, keeping the base stem", () => {
    const group = first(groupFiles([print("x (3).gcode.3mf"), print("x.gcode.3mf")]));
    expect(group.stem).toBe("x");
    expect(group.files).toHaveLength(2);
  });
  it("keeps a real x (2) source with its own print", () => {
    const items = groupFiles([f("x.stl", "stl"), f("x (2).stl", "stl"), print("x (2).gcode.3mf")]);
    expect(items).toHaveLength(2);
    expect(items.map((i) => (i.type === "group" ? i.group.stem : "file"))).toEqual(["file", "x (2)"]);
  });
  it("does not join across folders or without a base file", () => {
    expect(groupFiles([f("a/x.stl", "stl"), print("b/x (2).gcode.3mf")]).every((i) => i.type === "file")).toBe(true);
    expect(groupFiles([f("y.stl", "stl"), print("x (2).gcode.3mf")]).every((i) => i.type === "file")).toBe(true);
  });
  it("only prints are joined", () => {
    expect(groupFiles([f("x.stl", "stl"), f("x (2).stl", "stl")]).every((i) => i.type === "file")).toBe(true);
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
  it("never groups docs", () => {
    const items = groupFiles([f("r.md", "md", "doc"), f("r.pdf", "pdf", "doc"), f("r.stl", "stl")]);
    expect(items.every((item) => item.type === "file")).toBe(true);
    const withModel = groupFiles([f("r.stl", "stl"), f("r.pdf", "pdf", "doc")]);
    expect(withModel).toHaveLength(2);
  });
  it("model + image form a 2-member group, image last", () => {
    const items = groupFiles([f("x.JPG", "jpg", "image"), f("x.stl", "stl"), f("x.gcode.3mf", "gcode_3mf", "sliced")]);
    expect(items).toHaveLength(1);
    const item = items[0];
    if (item.type !== "group") throw new Error("expected group");
    expect(item.group.files.map((file) => file.format)).toEqual(["stl", "gcode_3mf", "jpg"]);
    const pair = groupFiles([f("y.stl", "stl"), f("y.png", "png", "image")]);
    expect(pair[0].type).toBe("group");
  });
  it("image-only stem collisions stay plain rows, in order", () => {
    const items = groupFiles([f("p.jpg", "jpg", "image"), f("p.png", "png", "image"), f("q.stl", "stl")]);
    expect(items).toHaveLength(3);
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

describe("OrcaSlicer variant selection", () => {
  const v = (rel: string, format: string, kind = "mesh") => ({ ...f(rel, format, kind), verified_at: "2026-01-01T00:00:00Z" }) as FileOut;
  const stl = v("x.stl", "stl");
  const project = v("x.3mf", "3mf");
  const sliced = v("x.gcode.3mf", "gcode_3mf", "sliced");
  const step = v("x.step", "step", "cad");

  it("picks the 3MF project, else the mesh/CAD file; never sliced output", () => {
    expect(pickOrcaVariant([stl, project, sliced])).toBe(project);
    expect(pickOrcaVariant([step, stl, sliced])).toBe(step);
    expect(pickOrcaVariant([sliced])).toBeNull();
    // An unverified 3MF is skipped.
    expect(pickOrcaVariant([{ ...project, verified_at: null } as FileOut, stl])).toBe(stl);
  });

  it("lists the other openable variants for 'Add X instead'", () => {
    expect(otherOrcaVariants([stl, project, sliced], project)).toEqual([stl]);
  });

  it("collapses a fully selected group to one variant, leaving partial groups and singles alone", () => {
    const [item] = groupFiles([stl, project, sliced]);
    if (item.type !== "group") throw new Error("expected a group");
    const single = v("solo.stl", "stl");
    const all = new Set([stl.id, project.id, sliced.id, single.id]);
    expect(collapseGroupsToVariant([stl, project, single], all, [item.group])).toEqual([single, project]);
    // Only the STL selected: the group is partial, so the file passes through.
    expect(collapseGroupsToVariant([stl], new Set([stl.id]), [item.group])).toEqual([stl]);
  });
});

describe("pickGroupThumb", () => {
  it("prefers a ready image, else the model file", () => {
    const stl = f("x.stl", "stl");
    const img = { ...f("x.jpg", "jpg", "image"), thumb_ready: true } as FileOut;
    expect(pickGroupThumb([stl, img])).toBe(img);
    const pending = { ...img, thumb_ready: false } as FileOut;
    expect(pickGroupThumb([stl, pending])).toBe(stl);
  });
});

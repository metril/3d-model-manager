import { isOrcaSlicerOpenable } from "@/api/orcaslicer";
import { byPickOrder } from "@/lib/slicers";
import { baseName, dirName } from "@/components/model-detail/explorer/tree";
import type { FileOut } from "@/api/types";

/** Variants of one part: same folder, same stem (`x.stl`, `x.3mf`, `x.gcode.3mf`). */
export interface FileGroup {
  key: string;
  folder: string;
  stem: string;
  files: FileOut[];
}

export type FileItem = { type: "file"; file: FileOut } | { type: "group"; group: FileGroup };

/** Only part-like kinds anchor groups; docs never group. Images join a group that has a model file. */
const GROUPABLE_KINDS = new Set(["mesh", "cad", "sliced", "gcode"]);
/** Chip/child order: source formats first, then the project, then sliced output. */
const isModel = (file: FileOut) => GROUPABLE_KINDS.has(file.kind);
const FORMAT_ORDER = ["step", "stp", "iges", "stl", "obj", "3mf", "gcode_3mf", "gcode"];

/** Base name minus its extension; `.gcode.3mf` loses both. */
export function stemOf(relPath: string): string {
  const name = baseName(relPath);
  const lower = name.toLowerCase();
  if (lower.endsWith(".gcode.3mf")) return name.slice(0, -".gcode.3mf".length);
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(0, dot) : name;
}

function formatRank(file: FileOut): number {
  if (file.kind === "image") return FORMAT_ORDER.length + 1;
  const i = FORMAT_ORDER.indexOf(file.format);
  return i === -1 ? FORMAT_ORDER.length : i;
}

const REPEAT_RE = /^(.+) \((\d+)\)$/;
const isPrint = (file: FileOut) => file.format === "gcode_3mf" || file.format === "gcode";
const isSource = (file: FileOut) => file.kind === "mesh" || file.kind === "cad" || file.format === "3mf";
const groupKey = (file: FileOut, stem = stemOf(file.rel_path)) => `${dirName(file.rel_path)}\0${stem.toLowerCase()}`;

/** Newest first: modified time, then id (newer uploads have larger ids). */
const newestFirst = (a: FileOut, b: FileOut) => (b.mtime ?? "").localeCompare(a.mtime ?? "") || b.id - a.id;

/** Groups files by folder + stem. Items keep the order of each group's first file;
 * groups of one collapse back to plain files. Members are ordered by format, then newest first.
 * A print `x (2).gcode.3mf` (a repeat print of `x`) joins the group of `x` in its folder unless
 * a real source file `x (2).stl|.3mf|...` exists, which keeps its own group with its print. */
export function groupFiles(files: FileOut[]): FileItem[] {
  const buckets = new Map<string, FileOut[]>();
  const order: (string | FileOut)[] = [];
  const present = new Set<string>();
  const sources = new Set<string>();
  for (const file of files) {
    if (!isModel(file) && file.kind !== "image") continue;
    present.add(groupKey(file));
    if (isSource(file)) sources.add(groupKey(file));
  }
  const repeats = new Set<FileOut>();
  const keyOf = (file: FileOut): string => {
    const own = groupKey(file);
    const m = isPrint(file) ? REPEAT_RE.exec(stemOf(file.rel_path)) : null;
    if (!m || sources.has(own)) return own;
    const base = groupKey(file, m[1]);
    if (!present.has(base)) return own;
    repeats.add(file);
    return base;
  };
  for (const file of files) {
    if (!isModel(file) && file.kind !== "image") {
      order.push(file);
      continue;
    }
    const key = keyOf(file);
    const bucket = buckets.get(key);
    if (bucket) bucket.push(file);
    else {
      buckets.set(key, [file]);
      order.push(key);
    }
  }
  return order.flatMap((entry): FileItem[] => {
    if (typeof entry !== "string") return [{ type: "file", file: entry }];
    const members = buckets.get(entry)!;
    if (members.length === 1) return [{ type: "file", file: members[0] }];
    if (!members.some(isModel)) return members.map((file) => ({ type: "file", file }));
    const sorted = [...members].sort((a, b) => formatRank(a) - formatRank(b) || newestFirst(a, b));
    const anchor = sorted.find((file) => !repeats.has(file)) ?? sorted[0];
    return [{ type: "group", group: { key: entry, folder: dirName(anchor.rel_path), stem: stemOf(anchor.rel_path), files: sorted } }];
  });
}

const MESH_VARIANT_ORDER = ["step", "stp", "stl", "obj"];

/** The one variant OrcaSlicer acts on for a group: the 3MF project if it is openable, otherwise
 * the mesh/CAD file (STEP, STL, OBJ in that order). Sliced output and images never qualify. */
export function pickOrcaVariant(files: FileOut[]): FileOut | null {
  const openable = files.filter((file) => !!file.verified_at && isOrcaSlicerOpenable(file)).sort(byPickOrder);
  return (
    openable.find((file) => file.format === "3mf") ??
    MESH_VARIANT_ORDER.map((format) => openable.find((file) => file.format === format)).find(Boolean) ??
    null
  );
}

/** The group's other openable variants (for "Add X instead" menu items). */
export function otherOrcaVariants(files: FileOut[], chosen: FileOut | null): FileOut[] {
  return files.filter((file) => file !== chosen && !!file.verified_at && isOrcaSlicerOpenable(file));
}

/** Bulk "Open/Add selected": a group whose members are ALL selected collapses to its one
 * OrcaSlicer variant instead of contributing every openable member (which would add the STL
 * and the 3MF of the same part). Partially selected groups and ungrouped files pass through. */
export function collapseGroupsToVariant(candidates: FileOut[], selectedIds: ReadonlySet<number>, groups: FileGroup[]): FileOut[] {
  const dropped = new Set<number>();
  const added: FileOut[] = [];
  for (const group of groups) {
    if (!group.files.every((file) => selectedIds.has(file.id))) continue;
    for (const file of group.files) dropped.add(file.id);
    const variant = pickOrcaVariant(group.files);
    if (variant) added.push(variant);
  }
  return [...candidates.filter((file) => !dropped.has(file.id)), ...added];
}

/** Group row thumbnail: a ready image member (real render/photo), else the mesh/CAD file, else the first. */
export function pickGroupThumb(files: FileOut[]): FileOut {
  return (
    files.find((file) => file.kind === "image" && file.thumb_ready) ??
    files.find((file) => file.kind === "mesh" || file.kind === "cad") ??
    files[0]
  );
}

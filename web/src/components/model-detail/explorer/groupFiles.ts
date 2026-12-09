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

/** Groups files by folder + stem. Items keep the order of each group's first file;
 * groups of one collapse back to plain files. Members are ordered by format. */
export function groupFiles(files: FileOut[]): FileItem[] {
  const buckets = new Map<string, FileOut[]>();
  const order: (string | FileOut)[] = [];
  for (const file of files) {
    if (!isModel(file) && file.kind !== "image") {
      order.push(file);
      continue;
    }
    const key = `${dirName(file.rel_path)}\0${stemOf(file.rel_path).toLowerCase()}`;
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
    const sorted = [...members].sort((a, b) => formatRank(a) - formatRank(b));
    return [
      {
        type: "group",
        group: { key: entry, folder: dirName(sorted[0].rel_path), stem: stemOf(sorted[0].rel_path), files: sorted },
      },
    ];
  });
}

/** Group row thumbnail: a ready image member (real render/photo), else the mesh/CAD file, else the first. */
export function pickGroupThumb(files: FileOut[]): FileOut {
  return (
    files.find((file) => file.kind === "image" && file.thumb_ready) ??
    files.find((file) => file.kind === "mesh" || file.kind === "cad") ??
    files[0]
  );
}

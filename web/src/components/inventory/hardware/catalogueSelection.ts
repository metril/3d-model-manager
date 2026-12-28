/** What is ticked for export: whole groups, single parts, and parts of a ticked
 * group taken out again. The server resolves it; nothing here needs the parts. */
import type { HardwareExportGroup, HardwareExportIn, HardwareExportMatch, HardwareGroup } from "@/api/types";

export interface Selection {
  /** By group and the search it was ticked under. */
  groups: ReadonlyMap<string, { gid: string; of: HardwareExportGroup }>;
  /** Parts ticked or taken out, each with its group. */
  ids: ReadonlyMap<number, string>;
  excluded: ReadonlyMap<number, string>;
}

export const NOTHING: Selection = { groups: new Map(), ids: new Map(), excluded: new Map() };

export const groupId = (g: HardwareGroup) => JSON.stringify([g.category, g.kind?.toLowerCase() ?? null, g.key]);

const entry = (gid: string, match: HardwareExportMatch) => `${gid}${JSON.stringify(match)}`;

const without = <K, V>(map: ReadonlyMap<K, V>, drop: (value: V) => boolean) => new Map([...map].filter(([, v]) => !drop(v)));

const touches = (s: Selection, gid: string) => [...s.groups.values()].some((g) => g.gid === gid);

export function groupState(s: Selection, group: HardwareGroup, match: HardwareExportMatch): boolean | "indeterminate" {
  const gid = groupId(group);
  const some = (map: ReadonlyMap<number, string>) => [...map.values()].includes(gid);
  if (s.groups.has(entry(gid, match)) && !some(s.excluded)) return true;
  return touches(s, gid) || some(s.ids) ? "indeterminate" : false;
}

export function toggleGroup(s: Selection, group: HardwareGroup, match: HardwareExportMatch): Selection {
  const gid = groupId(group);
  const rest = { ids: without(s.ids, (g) => g === gid), excluded: without(s.excluded, (g) => g === gid) };
  if (groupState(s, group, match) === true) return { ...rest, groups: without(s.groups, (g) => g.gid === gid) };
  const of: HardwareExportGroup = { ...match, category: group.category, kind: group.kind ?? undefined, key: group.key };
  return { ...rest, groups: new Map(s.groups).set(entry(gid, match), { gid, of }) };
}

export const partTicked = (s: Selection, id: number, group: HardwareGroup, match: HardwareExportMatch) =>
  !s.excluded.has(id) && (s.ids.has(id) || s.groups.has(entry(groupId(group), match)));

export function togglePart(s: Selection, id: number, group: HardwareGroup, match: HardwareExportMatch): Selection {
  const gid = groupId(group);
  const ids = new Map(s.ids);
  const excluded = new Map(s.excluded);
  if (partTicked(s, id, group, match)) {
    ids.delete(id);
    // Out of every ticking of its group, whatever search that was under.
    if (touches(s, gid)) excluded.set(id, gid);
  } else {
    excluded.delete(id);
    if (!s.groups.has(entry(gid, match))) ids.set(id, gid);
  }
  return { groups: s.groups, ids, excluded };
}

export const selected = (s: Selection): HardwareExportIn | null =>
  s.groups.size || s.ids.size
    ? { ids: [...s.ids.keys()], groups: [...s.groups.values()].map((g) => g.of), exclude: [...s.excluded.keys()] }
    : null;

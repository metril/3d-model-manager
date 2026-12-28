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

export const groupId = (g: HardwareGroup) => JSON.stringify([g.category, g.kind_key ?? null, g.key]);

/** What of a search narrows a group: kind and category are the group's own. */
function narrowing({ category: _category, kind: _kind, ...rest }: HardwareExportMatch) {
  return rest;
}

const entry = (gid: string, match: HardwareExportMatch) => `${gid}${JSON.stringify(narrowing(match))}`;

/** Ticked whole under this search, or with no narrowing at all. */
const covers = (s: Selection, gid: string, match: HardwareExportMatch) => s.groups.has(entry(gid, match)) || s.groups.has(entry(gid, {}));

const without = <K, V>(map: ReadonlyMap<K, V>, drop: (value: V) => boolean) => new Map([...map].filter(([, v]) => !drop(v)));

const touches = (s: Selection, gid: string) => [...s.groups.values()].some((g) => g.gid === gid);

export function groupState(s: Selection, group: HardwareGroup, match: HardwareExportMatch): boolean | "indeterminate" {
  const gid = groupId(group);
  const some = (map: ReadonlyMap<number, string>) => [...map.values()].includes(gid);
  if (covers(s, gid, match) && !some(s.excluded)) return true;
  return touches(s, gid) || some(s.ids) ? "indeterminate" : false;
}

export function toggleGroup(s: Selection, group: HardwareGroup, match: HardwareExportMatch): Selection {
  const gid = groupId(group);
  const narrow = narrowing(match);
  const narrowed = Object.keys(narrow).length > 0;
  const others = without(s.groups, (g) => g.gid === gid);
  const rest = { ids: without(s.ids, (g) => g === gid), excluded: without(s.excluded, (g) => g === gid) };
  if (groupState(s, group, match) === true || (narrowed && covers(s, gid, match))) return { ...rest, groups: others };
  const of: HardwareExportGroup = { ...narrow, category: group.category, kind: group.kind ?? undefined, key: group.key };
  const add = (groups: Selection["groups"]) => new Map(groups).set(entry(gid, match), { gid, of });
  // A narrower ticking adds to what is there; the whole group takes its place.
  return narrowed ? { groups: add(s.groups), ids: s.ids, excluded: s.excluded } : { ...rest, groups: add(others) };
}

/** Every one of these groups ticked under this search, whatever it was before. */
export function tickGroups(s: Selection, groups: HardwareGroup[], match: HardwareExportMatch): Selection {
  const narrow = narrowing(match);
  const narrowed = Object.keys(narrow).length > 0;
  const added = new Map(groups.map((g) => [groupId(g), g]));
  // Taken out under another search of a narrowed group: it stays out.
  const elsewhere = new Set([...s.groups].filter(([key, g]) => key !== entry(g.gid, match)).map(([, g]) => g.gid));
  const out: Map<string, { gid: string; of: HardwareExportGroup }> = new Map(narrowed ? s.groups : without(s.groups, (g) => added.has(g.gid)));
  for (const [gid, group] of added)
    out.set(entry(gid, match), { gid, of: { ...narrow, category: group.category, kind: group.kind ?? undefined, key: group.key } });
  return {
    groups: out,
    ids: narrowed ? s.ids : without(s.ids, (g) => added.has(g)),
    excluded: without(s.excluded, (g) => added.has(g) && !(narrowed && elsewhere.has(g))),
  };
}

export const partTicked = (s: Selection, id: number, group: HardwareGroup, match: HardwareExportMatch) =>
  !s.excluded.has(id) && (s.ids.has(id) || covers(s, groupId(group), match));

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
    if (!covers(s, gid, match)) ids.set(id, gid);
  }
  return { groups: s.groups, ids, excluded };
}

export const selected = (s: Selection): HardwareExportIn | null =>
  s.groups.size || s.ids.size
    ? { ids: [...s.ids.keys()], groups: [...s.groups.values()].map((g) => g.of), exclude: [...s.excluded.keys()] }
    : null;

/** Which rows of an import are ticked, without holding them all: whole statuses,
 * then the rows taken out of them and the rows added to them. */
import type { HardwareImportRow, HardwareImportRowStatus as Status, HardwareImportSelect } from "@/api/types";

export const TAKEABLE: Status[] = ["new", "changed", "same"];

export interface Selection {
  base: Status[];
  on: ReadonlyMap<number, Status>;
  off: ReadonlyMap<number, Status>;
  /** Rows whose differences are taken too; each of them is ticked. */
  take: ReadonlySet<number>;
  takeAll: boolean;
}

/** What adds something is ticked to begin with; differences stay as they are all the same. */
export const initialSelection = (): Selection => ({
  base: ["new", "changed"],
  on: new Map(),
  off: new Map(),
  take: new Set(),
  takeAll: false,
});

export type Pickable = Pick<HardwareImportRow, "n" | "status">;

export const isPicked = (s: Selection, row: Pickable) =>
  row.status !== "refused" && (s.base.includes(row.status) ? !s.off.has(row.n) : s.on.has(row.n));

export const pickedCount = (s: Selection, counts: Record<Status, number>) =>
  s.base.reduce((sum, status) => sum + counts[status], 0) - s.off.size + s.on.size;

export function setRows(s: Selection, rows: Pickable[], value: boolean): Selection {
  const on = new Map(s.on);
  const off = new Map(s.off);
  const take = new Set(s.take);
  for (const { n, status } of rows) {
    if (status === "refused") continue;
    const whole = s.base.includes(status);
    if (value) {
      off.delete(n);
      if (!whole) on.set(n, status);
    } else {
      on.delete(n);
      take.delete(n);
      if (whole) off.set(n, status);
    }
  }
  return { ...s, on, off, take };
}

export function setTake(s: Selection, row: Pickable, value: boolean): Selection {
  const next = value ? setRows(s, [row], true) : s;
  const take = new Set(next.take);
  if (value) take.add(row.n);
  else take.delete(row.n);
  return { ...next, take };
}

export function setStatuses(s: Selection, statuses: Status[], value: boolean): Selection {
  const keep = (m: ReadonlyMap<number, Status>) => new Map([...m].filter(([, status]) => !statuses.includes(status)));
  const rest = s.base.filter((x) => !statuses.includes(x));
  // Only changed rows have differences.
  const take = !value && statuses.includes("changed") ? new Set<number>() : s.take;
  return { ...s, base: value ? [...rest, ...statuses] : rest, on: keep(s.on), off: keep(s.off), take };
}

/** Whether whole statuses are ticked: all, none or a part. */
export function statusesState(s: Selection, statuses: Status[], counts: Record<Status, number>): boolean | "indeterminate" {
  let total = 0;
  let picked = 0;
  for (const status of statuses) {
    total += counts[status];
    const of = (m: ReadonlyMap<number, Status>) => [...m.values()].filter((x) => x === status).length;
    picked += s.base.includes(status) ? counts[status] - of(s.off) : of(s.on);
  }
  if (!total || !picked) return false;
  return picked === total ? true : "indeterminate";
}

export function applyBody(s: Selection): HardwareImportSelect {
  const on = [...s.on.keys()];
  const take = { ...(s.takeAll ? { take_all: true } : s.take.size && { take: [...s.take] }) };
  if (!s.base.length) return { rows: on, ...take };
  return { status: s.base, exclude: [...s.off.keys()], ...(on.length && { include: on }), ...take };
}

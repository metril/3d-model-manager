/** Which rows of an import are ticked, without holding them all: whole statuses,
 * then the rows taken out of them and the rows added to them. A "differs" row is
 * ticked to take the pack's values; unticked, what differs stays. How many rows
 * the choice changes is the server's to say (`dry_run`). */
import type { HardwareImportRow, HardwareImportRowStatus as Status, HardwareImportSelect } from "@/api/types";

/** What ticking everything at once takes: nothing of one's own is replaced. */
export const HARMLESS: Status[] = ["new", "adds"];

export interface Selection {
  base: Status[];
  on: ReadonlyMap<number, Status>;
  off: ReadonlyMap<number, Status>;
  /** Rows whose differences are taken. */
  take: ReadonlySet<number>;
  /** Take quantities as one's own stock. */
  stock: boolean;
}

export const initialSelection = (): Selection => ({ base: [...HARMLESS], on: new Map(), off: new Map(), take: new Set(), stock: false });

export type Pickable = Pick<HardwareImportRow, "n" | "status"> &
  Partial<Pick<HardwareImportRow, "stocks" | "differences" | "blocked">>;

const takable = (row: Pickable) => Object.keys(row.differences ?? {}).some((field) => !(field in (row.blocked ?? {})));

export function canPick(s: Selection, row: Pickable) {
  if (row.status === "differs") return takable(row);
  return HARMLESS.includes(row.status) || (s.stock && Boolean(row.stocks));
}

export function isPicked(s: Selection, row: Pickable) {
  if (!canPick(s, row)) return false;
  if (row.status === "differs") return s.take.has(row.n);
  // A row that only gives stock is ticked unless taken out.
  if (!HARMLESS.includes(row.status)) return !s.off.has(row.n);
  return s.base.includes(row.status) ? !s.off.has(row.n) : s.on.has(row.n);
}

export function setRows(s: Selection, rows: Pickable[], value: boolean): Selection {
  const on = new Map(s.on);
  const off = new Map(s.off);
  const take = new Set(s.take);
  for (const row of rows) {
    if (!canPick(s, row)) continue;
    const { n, status } = row;
    if (status === "differs") {
      if (value) take.add(n);
      else take.delete(n);
      continue;
    }
    const whole = !HARMLESS.includes(status) || s.base.includes(status);
    if (value) {
      off.delete(n);
      if (!whole) on.set(n, status);
    } else {
      on.delete(n);
      if (whole) off.set(n, status);
    }
  }
  return { ...s, on, off, take };
}

export function setStatuses(s: Selection, statuses: Status[], value: boolean): Selection {
  const keep = (m: ReadonlyMap<number, Status>) => new Map([...m].filter(([, status]) => !statuses.includes(status)));
  const rest = s.base.filter((x) => !statuses.includes(x));
  return { ...s, base: value ? [...rest, ...statuses] : rest, on: keep(s.on), off: keep(s.off) };
}

/** Whether whole statuses are ticked: all, none or a part. */
export function statusesState(s: Selection, statuses: Status[], counts: Partial<Record<Status, number>>): boolean | "indeterminate" {
  let total = 0;
  let picked = 0;
  for (const status of statuses) {
    const count = counts[status] ?? 0;
    total += count;
    const of = (m: ReadonlyMap<number, Status>) => [...m.values()].filter((x) => x === status).length;
    if (status === "differs") picked += s.take.size;
    else picked += s.base.includes(status) ? count - of(s.off) : of(s.on);
  }
  if (!total || !picked) return false;
  return picked >= total ? true : "indeterminate";
}

export function applyBody(s: Selection): HardwareImportSelect {
  const on = [...s.on.keys()];
  const rest = {
    exclude: [...s.off.keys()],
    ...(s.take.size && { take: [...s.take] }),
    ...(s.stock && { stock: true }),
  };
  if (!s.base.length) return { rows: on, ...rest };
  return { status: s.base, ...(on.length && { include: on }), ...rest };
}

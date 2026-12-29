/** What `/inventory/hardware` keeps in its address. */
export interface HardwareSearch {
  tab?: string;
  /** A catalogue entry to show on arrival. */
  part?: number;
  q?: string;
  /** A category, or `custom:` and a kind of one's own. */
  kind?: string;
  thread?: string;
  head?: string;
  from?: string;
  to?: string;
  mine?: boolean;
}

// The router reads `608` as a number: it is text here.
const text = (v: unknown) => (typeof v === "string" || typeof v === "number") && String(v) !== "" ? String(v) : undefined;

export function parseHardwareSearch(search: Record<string, unknown>): HardwareSearch {
  return {
    tab: typeof search.tab === "string" ? search.tab : undefined,
    part: typeof search.part === "number" ? search.part : undefined,
    q: text(search.q),
    kind: text(search.kind),
    thread: text(search.thread),
    head: text(search.head),
    from: text(search.from),
    to: text(search.to),
    mine: search.mine === true ? true : undefined,
  };
}

/** A length filter as typed, `8` or `8mm`; undefined: none, null: not a length. */
export function parseLength(value: string | undefined): number | null | undefined {
  const typed = value?.trim();
  if (!typed) return undefined;
  const found = /^(\d+(?:\.\d*)?|\.\d+)\s*(?:mm)?$/i.exec(typed);
  return found ? Number(found[1]) : null;
}

/** How many of the panel's filters are on; a length counts once. */
export const filtersOn = (s: HardwareSearch) => [s.kind, s.thread, s.head, s.from || s.to, s.mine].filter(Boolean).length;

/** Where a key is in its life, re-rendering only when the text would change. */
import { useCallback, useSyncExternalStore } from "react";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const MAX_DELAY = 2 ** 31 - 1;

export type ExpiryKind = "never" | "date" | "days" | "hours" | "minutes" | "expired";

export interface Expiry {
  kind: ExpiryKind;
  /** Days, hours or minutes left, for those kinds. */
  count: number;
}

/** `next` is the ms until the state changes, or null when it never will. */
export function expiryAt(expiresAt: string | null, now: number): Expiry & { next: number | null } {
  if (expiresAt === null) return { kind: "never", count: 0, next: null };
  const left = new Date(expiresAt).getTime() - now;
  if (!(left > 0)) return { kind: "expired", count: 0, next: null };
  if (left > 7 * DAY) return { kind: "date", count: 0, next: left - 7 * DAY };
  const [kind, unit] =
    left > DAY ? (["days", DAY] as const) : left > HOUR ? (["hours", HOUR] as const) : (["minutes", MINUTE] as const);
  const count = Math.ceil(left / unit);
  return { kind, count, next: left - (count - 1) * unit };
}

export function useExpiry(expiresAt: string | null): Expiry {
  const subscribe = useCallback(
    (onChange: () => void) => {
      let id: ReturnType<typeof setTimeout> | undefined;
      const arm = () => {
        const { next } = expiryAt(expiresAt, Date.now());
        if (next === null) return;
        id = setTimeout(
          () => {
            onChange();
            arm();
          },
          Math.min(next, MAX_DELAY),
        );
      };
      arm();
      return () => clearTimeout(id);
    },
    [expiresAt],
  );
  const snapshot = useSyncExternalStore(subscribe, () => {
    const { kind, count } = expiryAt(expiresAt, Date.now());
    return `${kind}:${count}`;
  });
  const [kind, count] = snapshot.split(":");
  return { kind: kind as ExpiryKind, count: Number(count) };
}

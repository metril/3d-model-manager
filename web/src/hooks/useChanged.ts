import { useState } from "react";

/**
 * True on mount and on every render where `value` differs from the last one
 * seen; also yields the previous value. Lets callers adjust state during
 * render instead of in an effect.
 */
export function useChanged<T>(value: T): readonly [boolean, T] {
  const [seen, setSeen] = useState<{ v: T } | null>(null);
  if (seen === null || seen.v !== value) {
    setSeen({ v: value });
    return [true, seen === null ? value : seen.v] as const;
  }
  return [false, value] as const;
}

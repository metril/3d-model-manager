import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

export const UNDO_DELAY_MS = 6000;

interface Pending<K> {
  keys: K[];
  timer: ReturnType<typeof setTimeout>;
  toastId: string | number;
}

export interface UndoDeleteOptions<K> {
  /** Performs the real delete. Rejecting (or throwing) restores the rows and calls `onError`. */
  commit: (keys: K[]) => Promise<unknown> | unknown;
  undoLabel: string;
  delayMs?: number;
  onError?: (error: unknown, keys: K[]) => void;
}

export interface UndoDelete<K> {
  /** Keys to hide from the list right now (pending delete or already deleted). */
  hidden: ReadonlySet<K>;
  /** Hides `keys` immediately and shows an Undo toast; the DELETE runs when it expires. */
  remove: (keys: K[], message: string) => void;
  /** Commits every pending delete now (also runs on unmount and on page hide). */
  flush: () => void;
}

/**
 * Delete-with-undo: rows disappear at once, a sonner toast offers Undo for
 * `delayMs` (6s), and only then does the real DELETE fire. Pending deletes are
 * flushed (committed, not cancelled) when the host unmounts or the tab hides, so
 * navigating away never silently drops the user's intent.
 */
export function useUndoDelete<K>({ commit, undoLabel, delayMs = UNDO_DELAY_MS, onError }: UndoDeleteOptions<K>): UndoDelete<K> {
  const [hidden, setHidden] = useState<ReadonlySet<K>>(new Set());
  const pending = useRef(new Set<Pending<K>>());
  const latest = useRef({ commit, onError });
  useEffect(() => {
    latest.current = { commit, onError };
  });

  const unhide = useCallback((keys: K[]) => {
    setHidden((prev) => {
      const next = new Set(prev);
      for (const key of keys) next.delete(key);
      return next;
    });
  }, []);

  const run = useCallback(
    (entry: Pending<K>) => {
      pending.current.delete(entry);
      clearTimeout(entry.timer);
      toast.dismiss(entry.toastId);
      void (async () => {
        try {
          await latest.current.commit(entry.keys);
        } catch (error) {
          unhide(entry.keys);
          latest.current.onError?.(error, entry.keys);
        }
      })();
    },
    [unhide],
  );

  const remove = useCallback(
    (keys: K[], message: string) => {
      if (keys.length === 0) return;
      setHidden((prev) => new Set([...prev, ...keys]));
      const entry = { keys } as Pending<K>;
      entry.toastId = toast(message, {
        duration: delayMs + 500,
        action: {
          label: undoLabel,
          onClick: () => {
            pending.current.delete(entry);
            clearTimeout(entry.timer);
            unhide(keys);
          },
        },
      });
      entry.timer = setTimeout(() => run(entry), delayMs);
      pending.current.add(entry);
    },
    [delayMs, run, undoLabel, unhide],
  );

  const flush = useCallback(() => {
    for (const entry of [...pending.current]) run(entry);
  }, [run]);

  useEffect(() => {
    const onHide = () => flush();
    window.addEventListener("pagehide", onHide);
    return () => {
      window.removeEventListener("pagehide", onHide);
      flush();
    };
  }, [flush]);

  return { hidden, remove, flush };
}

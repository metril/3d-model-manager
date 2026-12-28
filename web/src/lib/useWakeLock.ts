import { useEffect } from "react";

/** Keeps the screen on while mounted. The browser drops the lock when the tab is
 * hidden, so it is asked for again on return. Silent where unsupported. */
export function useWakeLock() {
  useEffect(() => {
    let lock: WakeLockSentinel | null = null;
    let left = false;
    let asking = false;

    async function request() {
      if (asking || left || document.visibilityState !== "visible" || (lock && !lock.released)) return;
      asking = true;
      try {
        const next = await navigator.wakeLock?.request("screen");
        if (left) void next?.release().catch(() => {});
        else lock = next ?? null;
      } catch {
        // Refused (battery saver, permissions): the screen may sleep.
      }
      asking = false;
    }

    const onVisible = () => void request();
    void request();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      left = true;
      document.removeEventListener("visibilitychange", onVisible);
      void lock?.release().catch(() => {});
    };
  }, []);
}

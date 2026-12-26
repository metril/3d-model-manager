/** Rebuilds a WebGL surface whose context is lost for good: a canvas moved out
 * of a destroyed pop-out document gets neither a lost nor a restored event. */
import { useCallback, useEffect, useState } from "react";

import { useOnRelocate } from "@/lib/windowRelocate";

export function createContextRecovery({
  rebuild,
  giveUp,
  grace = 1000,
  stable = 5000,
  maxRebuilds = 3,
}: {
  rebuild: () => void;
  giveUp: () => void;
  grace?: number;
  /** A context that lived this long resets the rebuild count. */
  stable?: number;
  maxRebuilds?: number;
}) {
  let surface: { canvas: HTMLCanvasElement; isLost: () => boolean; born: number } | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let hiddenDoc: Document | null = null;
  let streak = 0;
  let before: (() => void) | undefined;

  const cancel = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    hiddenDoc?.removeEventListener("visibilitychange", check);
    hiddenDoc = null;
  };
  const decide = () => {
    timer = null;
    if (!surface?.isLost()) return;
    const doc = surface.canvas.ownerDocument;
    if (doc.hidden) {
      hiddenDoc = doc;
      doc.addEventListener("visibilitychange", check);
      return;
    }
    if (Date.now() - surface.born >= stable) streak = 0;
    surface = null;
    if (streak >= maxRebuilds) return giveUp();
    streak += 1;
    before?.();
    rebuild();
  };
  /** Looks again after the grace period. */
  const check = () => {
    if (!surface) return;
    cancel();
    timer = setTimeout(decide, grace);
  };

  return {
    check,
    dispose: cancel,
    /** Runs ahead of each rebuild, while the old surface is still there. */
    beforeRebuild(fn: (() => void) | undefined) {
      before = fn;
    },
    watch(canvas: HTMLCanvasElement, isLost: () => boolean) {
      surface = { canvas, isLost, born: Date.now() };
      const lost = (e: Event) => {
        e.preventDefault(); // allow restoration
        check();
      };
      canvas.addEventListener("webglcontextlost", lost);
      canvas.addEventListener("webglcontextrestored", cancel);
      check();
      return () => {
        canvas.removeEventListener("webglcontextlost", lost);
        canvas.removeEventListener("webglcontextrestored", cancel);
        if (surface?.canvas === canvas) {
          surface = null;
          cancel();
        }
      };
    },
  };
}

/** Key the canvas on `generation`, pass it to `watch`; `failed` means give up.
 * Also checks whenever the dock moves the panel between windows. */
export function useContextRecovery(onRebuild?: () => void) {
  const [generation, setGeneration] = useState(0);
  const [failed, setFailed] = useState(false);
  const [recovery] = useState(() =>
    createContextRecovery({ rebuild: () => setGeneration((g) => g + 1), giveUp: () => setFailed(true) }),
  );
  useEffect(() => recovery.beforeRebuild(onRebuild));
  useEffect(() => recovery.dispose, [recovery]);
  useOnRelocate(recovery.check);
  const watch = useCallback(
    (canvas: HTMLCanvasElement, isLost: () => boolean) => recovery.watch(canvas, isLost),
    [recovery],
  );
  return { generation, failed, watch };
}

import { useCallback, useEffect, useRef, type UIEvent } from "react";
import type { IDockviewPanelProps } from "dockview-react";

/** A dock takes a hidden tab's content out of the page, which forgets how far
 * it was scrolled. Spread the result on the panel's scrolling box. */
export function useKeptScroll(api: Pick<IDockviewPanelProps["api"], "onDidVisibilityChange">) {
  const ref = useRef<HTMLDivElement>(null);
  const top = useRef(0);
  useEffect(() => {
    const listener = api.onDidVisibilityChange(({ isVisible }) => {
      const box = ref.current;
      // The next frame: it is back in the page by then, popped out or not.
      if (isVisible && box) box.ownerDocument.defaultView!.requestAnimationFrame(() => (box.scrollTop = top.current));
    });
    return () => listener.dispose();
  }, [api]);
  const onScroll = useCallback((event: UIEvent<HTMLDivElement>) => {
    top.current = event.currentTarget.scrollTop;
  }, []);
  return { ref, onScroll };
}

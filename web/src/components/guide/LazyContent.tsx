import { useEffect, useRef, useState, type ReactNode } from "react";

/** The nearest box that scrolls; `null`: the window does. */
function scroller(element: HTMLElement): HTMLElement | null {
  const view = element.ownerDocument.defaultView!;
  for (let box = element.parentElement; box && box !== element.ownerDocument.body; box = box.parentElement)
    if (/auto|scroll/.test(view.getComputedStyle(box).overflowY)) return box;
  return null;
}

/** Its children exist only near the visible area. Once they have, their height
 * is kept when they go, so scrolling doesn't jump. */
export function LazyContent({ children, className }: { children: ReactNode; className?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");

  useEffect(() => {
    const element = ref.current!;
    const view = element.ownerDocument.defaultView!;
    // The element's own window: a popped-out panel has another.
    if (!view.IntersectionObserver) return;
    let observer: IntersectionObserver | undefined;
    const watch = () => {
      observer = new view.IntersectionObserver(
        (entries) => {
          const visible = entries[entries.length - 1].isIntersecting;
          // Focus stays where the keyboard left it.
          if (!visible && element.contains(element.ownerDocument.activeElement)) return;
          if (!visible && element.childElementCount) {
            // A hidden dock panel measures nothing: its rows stay as they are.
            if (!element.offsetHeight) return;
            element.style.minHeight = `${element.offsetHeight}px`;
          }
          setNear(visible);
        },
        { root: scroller(element), rootMargin: "100% 0px" },
      );
      observer.observe(element);
    };
    // A dock panel renders before it is in the page, where its scroller can't
    // be told. The first size comes once it is.
    const attached = new view.ResizeObserver(() => {
      if (!element.isConnected) return;
      attached.disconnect();
      watch();
    });
    attached.observe(element);
    return () => {
      attached.disconnect();
      observer?.disconnect();
    };
  }, []);

  useEffect(() => {
    if (near && ref.current) ref.current.style.minHeight = "";
  }, [near]);

  return (
    <div ref={ref} className={className ?? "min-h-24"}>
      {near && children}
    </div>
  );
}

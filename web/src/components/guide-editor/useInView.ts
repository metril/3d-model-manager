import { useCallback, useState } from "react";

/** Whether an element is near the visible part of its scroll pane, and its last height. */
export function useInView(estimate = 36) {
  const [inView, setInView] = useState(() => typeof IntersectionObserver === "undefined");
  const [height, setHeight] = useState(estimate);
  const ref = useCallback((node: HTMLElement | null) => {
    if (!node || typeof IntersectionObserver === "undefined") return;
    let root = node.parentElement;
    while (root && !/auto|scroll/.test(getComputedStyle(root).overflowY)) root = root.parentElement;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry.isIntersecting && entry.boundingClientRect.height) setHeight(entry.boundingClientRect.height);
        setInView(entry.isIntersecting);
      },
      { root, rootMargin: "200px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return { ref, inView, height };
}

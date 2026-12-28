import { useCallback, useState } from "react";

type Seen = (entry: IntersectionObserverEntry) => void;
// Shared, one per scroll pane: a list may hold thousands of rows.
const panes = new WeakMap<Element, Element | null>();
const observers = new Map<Element | null, { observer: IntersectionObserver; seen: Map<Element, Seen> }>();

function paneOf(node: Element | null): Element | null {
  if (!node || /auto|scroll/.test(getComputedStyle(node).overflowY)) return node;
  let pane = panes.get(node);
  if (pane === undefined) panes.set(node, (pane = paneOf(node.parentElement)));
  return pane;
}

function watch(node: Element, seen: Seen): () => void {
  const root = paneOf(node.parentElement);
  let shared = observers.get(root);
  if (!shared) {
    const calls = new Map<Element, Seen>();
    const observer = new IntersectionObserver((entries) => entries.forEach((e) => calls.get(e.target)?.(e)), {
      root,
      rootMargin: "200px",
    });
    observers.set(root, (shared = { observer, seen: calls }));
  }
  const { observer, seen: calls } = shared;
  calls.set(node, seen);
  observer.observe(node);
  return () => {
    observer.unobserve(node);
    calls.delete(node);
    if (!calls.size) {
      observer.disconnect();
      observers.delete(root);
    }
  };
}

/** Whether an element is near the visible part of its scroll pane, and its last height. */
export function useInView(estimate = 36) {
  const [inView, setInView] = useState(() => typeof IntersectionObserver === "undefined");
  const [height, setHeight] = useState(estimate);
  const ref = useCallback((node: HTMLElement | null) => {
    if (!node || typeof IntersectionObserver === "undefined") return;
    return watch(node, (entry) => {
      if (!entry.isIntersecting && entry.boundingClientRect.height) setHeight(entry.boundingClientRect.height);
      setInView(entry.isIntersecting);
    });
  }, []);
  return { ref, inView, height };
}

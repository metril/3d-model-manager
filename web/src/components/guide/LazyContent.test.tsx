import { render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { LazyContent } from "./LazyContent";

afterEach(() => vi.unstubAllGlobals());

it("takes its scroller once it is in the page", () => {
  const roots: (Element | null | undefined)[] = [];
  let sized!: () => void;
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(_: unknown, options: IntersectionObserverInit) {
        roots.push(options.root as Element);
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: () => void) {
        sized = callback;
      }
      observe() {}
      disconnect() {}
    },
  );
  // As a dock panel: rendered before its box is in the document.
  const box = document.createElement("div");
  box.style.overflowY = "auto";
  render(<LazyContent>x</LazyContent>, { container: box.appendChild(document.createElement("div")), baseElement: box });
  sized();
  expect(roots).toEqual([]);
  document.body.appendChild(box);
  sized();
  expect(roots).toEqual([box]);
  box.remove();
});

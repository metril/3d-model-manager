import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { useInView } from "./useInView";

afterEach(() => vi.unstubAllGlobals());

function Row() {
  const { ref, inView, height } = useInView();
  return (
    <div ref={ref} data-testid="row" data-height={height}>
      {inView ? "content" : null}
    </div>
  );
}

it("renders content only in view and keeps the last height", () => {
  let report: (entry: object) => void = () => {};
  let target: Element | undefined;
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(callback: (entries: object[]) => void) {
        report = (entry) => callback([{ target, ...entry }]);
      }
      observe(node: Element) {
        target = node;
      }
      unobserve() {}
      disconnect() {}
    },
  );
  render(<Row />);
  const row = screen.getByTestId("row");
  expect(row.textContent).toBe("");
  act(() => report({ isIntersecting: true, boundingClientRect: { height: 56 } }));
  expect(row.textContent).toBe("content");
  act(() => report({ isIntersecting: false, boundingClientRect: { height: 56 } }));
  expect(row.textContent).toBe("");
  expect(row.dataset.height).toBe("56");
});

import { fireEvent, render } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { useKeptScroll } from "./useKeptScroll";

it("puts a panel back where it was scrolled when its tab returns", () => {
  vi.stubGlobal("requestAnimationFrame", (fn: () => void) => fn());
  let visibility!: (event: { isVisible: boolean }) => void;
  const api = {
    onDidVisibilityChange: (fn: typeof visibility) => {
      visibility = fn;
      return { dispose: () => {} };
    },
  };
  function Panel() {
    const scroll = useKeptScroll(api);
    return <div {...scroll} />;
  }
  const box = render(<Panel />).container.firstChild as HTMLElement;
  box.scrollTop = 300;
  fireEvent.scroll(box);
  visibility({ isVisible: false });
  box.scrollTop = 0; // as taking it out of the page does
  visibility({ isVisible: true });
  expect(box.scrollTop).toBe(300);
  vi.unstubAllGlobals();
});

import { describe, expect, it, vi } from "vitest";

import { returnOnPagehide } from "./popoutReturn";

describe("returnOnPagehide", () => {
  it("replays pagehide as beforeunload", () => {
    const win = new EventTarget() as Window;
    const dock = vi.fn();
    win.addEventListener("beforeunload", dock);
    returnOnPagehide(win);
    win.dispatchEvent(new Event("pagehide"));
    expect(dock).toHaveBeenCalledTimes(1);
  });
});

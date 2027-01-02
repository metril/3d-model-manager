import { describe, expect, it } from "vitest";

import { createHostResizeObserver } from "@/components/viewer/hostResizeObserver";

function fakeWindow(log: string[], name: string) {
  return class {
    observe() { log.push(`${name} observe`); }
    unobserve() {}
    disconnect() { log.push(`${name} disconnect`); }
  };
}

describe("createHostResizeObserver", () => {
  it("observes through the element's own window, and again after a move", () => {
    const log: string[] = [];
    const doc = { defaultView: { ResizeObserver: fakeWindow(log, "main") } };
    const el = { ownerDocument: doc } as unknown as Element;
    const host = createHostResizeObserver();
    const observer = new host.Observer(() => {});
    observer.observe(el);
    expect(log).toEqual(["main observe"]);

    (el as unknown as { ownerDocument: unknown }).ownerDocument = { defaultView: { ResizeObserver: fakeWindow(log, "popout") } };
    host.relocate();
    expect(log).toEqual(["main observe", "main disconnect", "popout observe"]);

    observer.disconnect();
    host.relocate();
    expect(log.slice(3)).toEqual(["popout disconnect"]);
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createContextRecovery } from "./contextRecovery";

function fakeSurface(lost = false) {
  const canvas = document.createElement("canvas");
  let hidden = false;
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  const state = { lost };
  return {
    canvas,
    state,
    isLost: () => state.lost,
    lose() {
      state.lost = true;
      const e = new Event("webglcontextlost", { cancelable: true });
      canvas.dispatchEvent(e);
      return e;
    },
    restore() {
      state.lost = false;
      canvas.dispatchEvent(new Event("webglcontextrestored"));
    },
    hide(value: boolean) {
      hidden = value;
      document.dispatchEvent(new Event("visibilitychange"));
    },
  };
}

describe("createContextRecovery", () => {
  const rebuild = vi.fn();
  const giveUp = vi.fn();
  const make = () => createContextRecovery({ rebuild, giveUp, grace: 1000, stable: 5000, maxRebuilds: 3 });

  beforeEach(() => {
    vi.useFakeTimers();
    rebuild.mockReset();
    giveUp.mockReset();
  });
  afterEach(() => vi.useRealTimers());

  it("does not rebuild a context restored in time", () => {
    const s = fakeSurface();
    make().watch(s.canvas, s.isLost);
    expect(s.lose().defaultPrevented).toBe(true);
    vi.advanceTimersByTime(500);
    s.restore();
    vi.advanceTimersByTime(5000);
    expect(rebuild).not.toHaveBeenCalled();
  });

  it("rebuilds once when the context is not restored", () => {
    const s = fakeSurface();
    make().watch(s.canvas, s.isLost);
    s.lose();
    vi.advanceTimersByTime(10_000);
    expect(rebuild).toHaveBeenCalledTimes(1);
  });

  it("finds a loss that sent no event when checked", () => {
    const s = fakeSurface();
    const r = make();
    r.watch(s.canvas, s.isLost);
    vi.advanceTimersByTime(2000);
    s.state.lost = true;
    r.check();
    vi.advanceTimersByTime(1000);
    expect(rebuild).toHaveBeenCalledTimes(1);
  });

  it("gives up when rebuilt contexts keep dying at once", () => {
    const r = make();
    for (let i = 0; i < 6; i++) {
      const s = fakeSurface(true);
      const off = r.watch(s.canvas, s.isLost);
      vi.advanceTimersByTime(1000);
      off();
    }
    expect(rebuild).toHaveBeenCalledTimes(3);
    expect(giveUp).toHaveBeenCalled();
  });

  it("keeps recovering losses spread over time", () => {
    const r = make();
    for (let i = 0; i < 6; i++) {
      const s = fakeSurface();
      const off = r.watch(s.canvas, s.isLost);
      vi.advanceTimersByTime(6000);
      s.lose();
      vi.advanceTimersByTime(1000);
      off();
    }
    expect(rebuild).toHaveBeenCalledTimes(6);
    expect(giveUp).not.toHaveBeenCalled();
  });

  it("waits for a hidden page to show", () => {
    const s = fakeSurface();
    make().watch(s.canvas, s.isLost);
    s.hide(true);
    s.lose();
    vi.advanceTimersByTime(10_000);
    expect(rebuild).not.toHaveBeenCalled();
    s.hide(false);
    vi.advanceTimersByTime(1000);
    expect(rebuild).toHaveBeenCalledTimes(1);
  });

  it("leaves no timers or listeners after cleanup", () => {
    const s = fakeSurface();
    const r = make();
    const off = r.watch(s.canvas, s.isLost);
    s.lose();
    off();
    expect(vi.getTimerCount()).toBe(0);
    s.lose();
    r.check();
    r.dispose();
    expect(vi.getTimerCount()).toBe(0);
    expect(rebuild).not.toHaveBeenCalled();
  });
});
